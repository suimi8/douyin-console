import { useState, useEffect, useCallback } from 'react'
import { api } from '../api'
import { t, useLang } from '../i18n'
import { ACCOUNT_OPS_DICT } from '../i18n/accountOps'

export interface SelfProductItem {
  id?: number
  account_id?: string
  title: string
  highlight?: string
  price_yuan: number
  original_price?: number
  sales_text?: string
  cover?: string
  images_json?: string | string[]
  shop_name?: string
  detail_url?: string
  tier_tag?: string
  category?: string
  stock_state?: string
  is_pinned?: number | boolean
  enabled?: number | boolean
  sort_order?: number
  delivery_type?: string
  delivery_note?: string
  platform?: string
  contact_tg?: string
  created_at?: number
  updated_at?: number
}

export interface AdSlotItem {
  slot_id: string
  title: string
  subtitle?: string
  badge?: string
  image_url?: string
  link_url?: string
  button_text?: string
  enabled: number | boolean
  sort_order?: number
}

export interface MallConfig {
  mall_enabled: boolean
  contact_tg: string
  contact_tg_url: string
  contact_qr: string
  show_cart_banner: boolean
  show_hero_banner: boolean
  notice?: string
}

interface AdProductManageModalProps {
  isOpen: boolean
  onClose: () => void
  initialTab?: 'products' | 'ads' | 'config' | 'merchant_16688'
  initialSlotId?: string
  onSuccess?: () => void
}

export const DELIVERY_TYPES = [
  { id: '16688_auto', get name() { return t('acctOps.mall.deliv16688Name') }, get badge() { return t('acctOps.mall.deliv16688Badge') } },
  { id: 'auto_card', get name() { return t('acctOps.mall.delivCardName') }, get badge() { return t('acctOps.mall.delivCardBadge') } },
  { id: 'express', get name() { return t('acctOps.mall.delivExpressName') }, get badge() { return t('acctOps.mall.delivExpressBadge') } },
  { id: 'manual_tg', get name() { return t('acctOps.mall.delivTgName') }, get badge() { return t('acctOps.mall.delivTgBadge') } },
  { id: 'download', get name() { return t('acctOps.mall.delivDownloadName') }, get badge() { return t('acctOps.mall.delivDownloadBadge') } },
  { id: 'official', get name() { return t('acctOps.mall.delivOfficialName') }, get badge() { return t('acctOps.mall.delivOfficialBadge') } },
  { id: 'custom', get name() { return t('acctOps.mall.delivCustomName') }, get badge() { return t('acctOps.mall.delivCustomBadge') } },
]

const PRESET_PLATFORM_KEYS = [
  'acctOps.mall.plat16688',
  'acctOps.mall.platTg',
  'acctOps.mall.platDouyin',
  'acctOps.mall.platTaobao',
  'acctOps.mall.platWeidian',
  'acctOps.mall.platFaka',
  'acctOps.mall.platIndie',
] as const
export const PRESET_PLATFORMS = PRESET_PLATFORM_KEYS.map((k) => ACCOUNT_OPS_DICT.zh[k])

const PRESET_SLOTS = [
  { id: 'promote_hero_banner', get name() { return t('acctOps.mall.slotHeroName') } },
  { id: 'cart_top_banner', get name() { return t('acctOps.mall.slotCartName') } },
]

export default function AdProductManageModal({
  isOpen,
  onClose,
  initialTab = 'products',
  initialSlotId,
  onSuccess,
}: AdProductManageModalProps) {
  useLang()
  const [activeTab, setActiveTab] = useState<'products' | 'ads' | 'config' | 'merchant_16688'>(initialTab)

  // 全局配置与总开关
  const [mallConfig, setMallConfig] = useState<MallConfig>({
    mall_enabled: true,
    contact_tg: '@suimigg',
    contact_tg_url: 'https://t.me/suimigg',
    contact_qr: '/tg_suimigg_qr.jpg',
    show_cart_banner: true,
    show_hero_banner: true,
    notice: '',
  })
  const [savingConfig, setSavingConfig] = useState<boolean>(false)

  // 商品列表与表单
  const [products, setProducts] = useState<SelfProductItem[]>([])
  const [loadingProducts, setLoadingProducts] = useState<boolean>(false)
  const [editingProduct, setEditingProduct] = useState<SelfProductItem | null>(null)
  const [isEditingFormOpen, setIsEditingFormOpen] = useState<boolean>(false)
  const [savingProduct, setSavingProduct] = useState<boolean>(false)

  // 16688 商家与插件配置
  const [m16688Config, setM16688Config] = useState<{
    gateway_url: string
    app_id: string
    secret: string
    enabled: boolean | number
    is_configured?: boolean
  }>({
    gateway_url: 'https://www.16688.com.cn/openApi',
    app_id: '',
    secret: '',
    enabled: true,
  })
  const [m16688Plugin, setM16688Plugin] = useState<any>(null)
  const [testing16688, setTesting16688] = useState<boolean>(false)
  const [testResult16688, setTestResult16688] = useState<any>(null)
  const [saving16688, setSaving16688] = useState<boolean>(false)
  const [m16688Balance, setM16688Balance] = useState<string | null>(null)
  const [checkingBalance, setCheckingBalance] = useState<boolean>(false)
  const [showSecret, setShowSecret] = useState<boolean>(false)

  const loadM16688 = useCallback(async () => {
    try {
      const res = await api.get<any>('/api/merchant/16688/config')
      if (res?.config) {
        setM16688Config(res.config)
      }
      if (res?.plugin) {
        setM16688Plugin(res.plugin)
      }
    } catch {}
  }, [])

  const handleSaveM16688 = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    try {
      setSaving16688(true)
      const res = await api.post<any>('/api/merchant/16688/config', m16688Config)
      if (res?.config) {
        setM16688Config(res.config)
      }
      showToast(t('acctOps.mall.m16688Saved'))
    } catch (err: any) {
      showToast(t('acctOps.mall.saveFail', { err: err.message || t('acctOps.mall.unknownErr') }))
    } finally {
      setSaving16688(false)
    }
  }

  const handleTest16688 = async () => {
    try {
      setTesting16688(true)
      setTestResult16688(null)
      const res = await api.post<any>('/api/merchant/16688/test', m16688Config)
      setTestResult16688(res)
      if (res?.ok) {
        showToast(t('acctOps.mall.m16688TestOk'))
      } else if (res?.reachable) {
        showToast(t('acctOps.mall.m16688TestWarn', { ms: res?.latency_ms ?? 0, msg: res?.msg || t('acctOps.mall.notPassed') }))
      } else {
        showToast(t('acctOps.mall.m16688TestErr', { msg: res?.msg || '' }))
      }
    } catch (err: any) {
      setTestResult16688({ ok: false, reachable: false, msg: err.message })
      showToast(t('acctOps.mall.testReqErr', { err: err.message }))
    } finally {
      setTesting16688(false)
    }
  }

  const handleCheckBalance = async () => {
    try {
      setCheckingBalance(true)
      const res = await api.get<any>('/api/merchant/16688/balance')
      if (res?.code === 1 && res?.data) {
        const bal = res.data.balance || res.data.money || 0
        setM16688Balance(`¥${parseFloat(bal).toFixed(2)}`)
        showToast(t('acctOps.mall.m16688BalToast', { bal: parseFloat(bal).toFixed(2) }))
      } else {
        setM16688Balance('--')
        showToast(t('acctOps.mall.m16688BalFail', { msg: res?.msg || t('acctOps.mall.noData') }))
      }
    } catch (err: any) {
      showToast(t('acctOps.mall.queryErr', { err: err.message }))
    } finally {
      setCheckingBalance(false)
    }
  }

  const handleImportSample16688 = async () => {
    try {
      const res = await api.post<any>('/api/merchant/16688/sync_to_mall', {
        goods_no: 'G16688_DEMO',
        title: t('acctOps.mall.m16688DemoTitle'),
        price: 39.9,
        market_price: 89.0,
        delivery_note: t('acctOps.mall.m16688DemoNote'),
      })
      if (res?.ok) {
        showToast(t('acctOps.mall.m16688ImportOk'))
        await loadProducts()
        if (onSuccess) onSuccess()
      }
    } catch (err: any) {
      showToast(t('acctOps.mall.importFail', { err: err.message }))
    }
  }


  // 广告位配置与表单
  const [adSlots, setAdSlots] = useState<AdSlotItem[]>([])
  const [selectedSlotId, setSelectedSlotId] = useState<string>(
    initialSlotId || 'promote_hero_banner'
  )
  const [adForm, setAdForm] = useState<AdSlotItem>({
    slot_id: initialSlotId || 'promote_hero_banner',
    title: '',
    subtitle: '',
    badge: t('acctOps.adBanner.defaultBadge'),
    image_url: '',
    link_url: '',
    button_text: t('acctOps.adBanner.defaultCta'),
    enabled: 1,
    sort_order: 0,
  })
  const [savingAd, setSavingAd] = useState<boolean>(false)

  // 状态反馈提示
  const [toastMsg, setToastMsg] = useState<string>('')
  const showToast = (msg: string) => {
    setToastMsg(msg)
    setTimeout(() => setToastMsg(''), 3000)
  }

  // 加载自营商城全局配置
  const loadMallConfig = useCallback(async () => {
    try {
      const res = await api.get<{ ok: boolean; config: MallConfig }>('/api/mall/config')
      if (res && res.config) {
        setMallConfig(res.config)
      }
    } catch {
      // 容错降级
    }
  }, [])

  // 保存全局总开关与TG联系方式
  const handleSaveConfig = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    try {
      setSavingConfig(true)
      const res = await api.post<{ ok: boolean; config: MallConfig }>('/api/mall/config', mallConfig)
      if (res && res.config) {
        setMallConfig(res.config)
      }
      showToast(t('acctOps.mall.globalSaved'))
      window.dispatchEvent(new CustomEvent('mall:config-updated', { detail: mallConfig }))
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(t('acctOps.mall.saveCfgFail', { err: err.message || t('acctOps.mall.unknownErr') }))
    } finally {
      setSavingConfig(false)
    }
  }

  // 加载自营商品列表
  const loadProducts = useCallback(async () => {
    try {
      setLoadingProducts(true)
      const res = await api.get<{ ok: boolean; products: SelfProductItem[] }>(
        '/api/self_products?include_all=true&limit=100'
      )
      if (res && res.products) {
        setProducts(res.products)
      }
    } catch (err: any) {
      showToast(t('acctOps.mall.loadProdsFail', { err: err.message || t('acctOps.mall.netErr') }))
    } finally {
      setLoadingProducts(false)
    }
  }, [])

  // 加载广告位配置
  const loadAdSlots = useCallback(async () => {
    try {
      const res = await api.get<{ ok: boolean; slots: AdSlotItem[] }>('/api/ads/slots?enabled_only=false')
      if (res && res.slots) {
        setAdSlots(res.slots)
        const current = res.slots.find((s) => s.slot_id === selectedSlotId)
        if (current) {
          setAdForm({ ...current })
        }
      }
    } catch (err: any) {
      showToast(t('acctOps.mall.loadAdsFail', { err: err.message || t('acctOps.mall.netErr') }))
    }
  }, [selectedSlotId])

  useEffect(() => {
    if (isOpen) {
      loadMallConfig()
      loadProducts()
      loadAdSlots()
      loadM16688()
      if (initialSlotId) {
        setSelectedSlotId(initialSlotId)
      }
      setActiveTab(initialTab)
    }
  }, [isOpen, initialTab, initialSlotId, loadMallConfig, loadProducts, loadAdSlots, loadM16688])

  // 切换广告位选择
  const handleSlotSelect = (slotId: string) => {
    setSelectedSlotId(slotId)
    const found = adSlots.find((s) => s.slot_id === slotId)
    if (found) {
      setAdForm({ ...found })
    } else {
      setAdForm({
        slot_id: slotId,
        title: '',
        subtitle: '',
        badge: t('acctOps.adBanner.defaultBadge'),
        image_url: '',
        link_url: '',
        button_text: t('acctOps.adBanner.defaultCta'),
        enabled: 1,
        sort_order: 0,
      })
    }
  }

  // 保存广告位
  const handleSaveAd = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!adForm.slot_id || !adForm.title) {
      showToast(t('acctOps.mall.adRequiredFields'))
      return
    }
    try {
      setSavingAd(true)
      await api.post('/api/ads/slots', adForm)
      showToast(t('acctOps.mall.adSaved'))
      window.dispatchEvent(new CustomEvent('ads:refresh'))
      await loadAdSlots()
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(t('acctOps.mall.saveFail', { err: err.message || t('acctOps.mall.unknownErr') }))
    } finally {
      setSavingAd(false)
    }
  }

  // 打开商品新增/编辑表单
  const handleOpenProductForm = (prod?: SelfProductItem) => {
    if (prod) {
      setEditingProduct({ ...prod })
    } else {
      setEditingProduct({
        title: '',
        highlight: '',
        price_yuan: 99.0,
        original_price: 199.0,
        sales_text: t('acctOps.mall.defaultSalesText'),
        cover: '',
        detail_url: '',
        shop_name: t('acctOps.mall.defaultShopName'),
        tier_tag: t('acctOps.promote.defaultSelfTag'),
        category: ACCOUNT_OPS_DICT.zh['acctOps.promote.catDigital'],
        stock_state: ACCOUNT_OPS_DICT.zh['acctOps.mall.stockNormal'],
        delivery_type: 'auto_card',
        delivery_note: t('acctOps.mall.defaultDelivNote'),
        platform: ACCOUNT_OPS_DICT.zh['acctOps.mall.platTg'],
        contact_tg: '@suimigg',
        is_pinned: 1,
        enabled: 1,
        sort_order: 0,
      })
    }
    setIsEditingFormOpen(true)
  }

  // 保存商品
  const handleSaveProduct = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!editingProduct?.title) {
      showToast(t('acctOps.mall.prodTitleReq'))
      return
    }
    try {
      setSavingProduct(true)
      await api.post('/api/self_products', editingProduct)
      showToast(t('acctOps.mall.prodSaved'))
      setIsEditingFormOpen(false)
      setEditingProduct(null)
      await loadProducts()
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(t('acctOps.mall.prodSaveFail', { err: err.message || t('acctOps.mall.unknownErr') }))
    } finally {
      setSavingProduct(false)
    }
  }

  // 快速切换商品上下架/置顶状态
  const handleToggleProductState = async (prod: SelfProductItem, field: 'enabled' | 'is_pinned') => {
    try {
      const updated = {
        ...prod,
        [field]: prod[field] ? 0 : 1,
      }
      await api.post('/api/self_products', updated)
      showToast(t('acctOps.mall.prodStatusUpdated'))
      await loadProducts()
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(t('acctOps.mall.updateFail', { err: err.message || t('acctOps.mall.unknownErr') }))
    }
  }

  // 删除商品
  const handleDeleteProduct = async (id?: number) => {
    if (!id) return
    if (!window.confirm(t('acctOps.mall.confirmDeleteProd'))) return
    try {
      await api.delete(`/api/self_products/${id}`)
      showToast(t('acctOps.mall.prodDeleted'))
      await loadProducts()
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(t('acctOps.mall.deleteFail', { err: err.message || t('acctOps.mall.unknownErr') }))
    }
  }

  if (!isOpen) return null

  return (
    <div
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        right: 0,
        bottom: 0,
        background: 'rgba(0, 0, 0, 0.65)',
        backdropFilter: 'blur(4px)',
        zIndex: 'var(--z-modal)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 16,
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        className="card"
        style={{
          width: '100%',
          maxWidth: 980,
          maxHeight: '92vh',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
          borderRadius: 16,
          boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.35)',
          background: 'var(--bg)',
          border: '1px solid var(--line)',
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: '16px 24px',
            borderBottom: '1px solid var(--line)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            background: 'var(--bg2)',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ fontSize: 24 }}>🛍️</span>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <h3 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: 'var(--fg)' }}>
                  {t('acctOps.mall.modalTitle')}
                </h3>
                <span
                  style={{
                    padding: '2px 8px',
                    borderRadius: 6,
                    fontSize: 11,
                    fontWeight: 800,
                    background: mallConfig.mall_enabled ? 'rgba(34, 197, 94, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                    color: mallConfig.mall_enabled ? '#16a34a' : '#ef4444',
                  }}
                >
                  {mallConfig.mall_enabled ? t('acctOps.mall.globalOnBadge') : t('acctOps.mall.globalOffBadge')}
                </span>
              </div>
              <p style={{ margin: '2px 0 0', fontSize: 12, color: 'var(--fg2)' }}>
                {t('acctOps.mall.modalSub')}
              </p>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button
              type="button"
              className={`btn btn-sm ${mallConfig.mall_enabled ? 'btn-danger' : 'btn-primary'}`}
              onClick={() => {
                const nextState = !mallConfig.mall_enabled
                setMallConfig({ ...mallConfig, mall_enabled: nextState })
                // 立即提交保存
                api.post('/api/mall/config', { mall_enabled: nextState })
                  .then(() => {
                    showToast(nextState ? t('acctOps.mall.toggleOnToast') : t('acctOps.mall.toggleOffToast'))
                    window.dispatchEvent(new CustomEvent('mall:config-updated', { detail: { ...mallConfig, mall_enabled: nextState } }))
                    if (onSuccess) onSuccess()
                  })
                  .catch((err) => showToast(t('acctOps.mall.toggleFail', { err: err.message })))
              }}
              style={{ fontWeight: 700, fontSize: 12 }}
            >
              {mallConfig.mall_enabled ? t('acctOps.mall.oneClickOff') : t('acctOps.mall.oneClickOn')}
            </button>

            <button
              type="button"
              className="btn btn-sm"
              onClick={onClose}
              style={{ fontSize: 16, padding: '4px 10px', borderRadius: 8 }}
            >
              ✕
            </button>
          </div>
        </div>

        {/* Tab Header */}
        <div
          style={{
            display: 'flex',
            padding: '8px 24px',
            gap: 12,
            borderBottom: '1px solid var(--line)',
            background: 'var(--bg)',
          }}
        >
          <button
            type="button"
            className={`btn btn-sm ${activeTab === 'products' ? 'btn-primary' : ''}`}
            onClick={() => {
              setActiveTab('products')
              setIsEditingFormOpen(false)
            }}
            style={{ fontWeight: 700 }}
          >
            {t('acctOps.mall.tabProducts', { n: products.length })}
          </button>

          <button
            type="button"
            className={`btn btn-sm ${activeTab === 'config' ? 'btn-primary' : ''}`}
            onClick={() => {
              setActiveTab('config')
              setIsEditingFormOpen(false)
            }}
            style={{ fontWeight: 700 }}
          >
            {t('acctOps.mall.tabConfig')}
          </button>

          <button
            type="button"
            className={`btn btn-sm ${activeTab === 'ads' ? 'btn-primary' : ''}`}
            onClick={() => {
              setActiveTab('ads')
              setIsEditingFormOpen(false)
            }}
            style={{ fontWeight: 700 }}
          >
            {t('acctOps.mall.tabAds')}
          </button>

          <button
            type="button"
            className={`btn btn-sm ${activeTab === 'merchant_16688' ? 'btn-primary' : ''}`}
            onClick={() => {
              setActiveTab('merchant_16688')
              setIsEditingFormOpen(false)
            }}
            style={{ fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 6 }}
          >
            <span>🔌</span>
            <span>{t('acctOps.mall.tab16688')}</span>
            <span style={{
              fontSize: 10,
              padding: '1px 5px',
              borderRadius: 4,
              background: m16688Config.is_configured ? 'rgba(34, 197, 94, 0.2)' : 'rgba(239, 68, 68, 0.2)',
              color: m16688Config.is_configured ? '#16a34a' : '#ef4444',
            }}>
              {m16688Config.is_configured ? t('acctOps.mall.configured') : t('acctOps.mall.unconfigured')}
            </span>
          </button>
        </div>

        {/* Toast Alert */}
        {toastMsg && (
          <div
            style={{
              padding: '8px 24px',
              background: 'rgba(59, 130, 246, 0.1)',
              color: 'var(--primary)',
              fontSize: 13,
              fontWeight: 600,
              borderBottom: '1px solid rgba(59, 130, 246, 0.2)',
            }}
          >
            {toastMsg}
          </div>
        )}

        {/* Body Content */}
        <div style={{ flex: 1, overflowY: 'auto', padding: 24 }}>
          {/* TAB 1: 自营商品库 */}
          {activeTab === 'products' && (
            <div>
              {isEditingFormOpen && editingProduct ? (
                /* 商品编辑/新建表单 */
                <form onSubmit={handleSaveProduct} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <h4 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
                      {editingProduct.id ? t('acctOps.mall.editProdTitle', { id: editingProduct.id }) : t('acctOps.mall.addProdTitle')}
                    </h4>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setIsEditingFormOpen(false)}
                    >
                      {t('acctOps.mall.backToList')}
                    </button>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldTitle')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        required
                        value={editingProduct.title}
                        onChange={(e) => setEditingProduct({ ...editingProduct, title: e.target.value })}
                        placeholder={t('acctOps.mall.phTitle')}
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldHighlight')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.highlight || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, highlight: e.target.value })}
                        placeholder={t('acctOps.mall.phHighlight')}
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  {/* 核心要求：发货方式与对接平台 */}
                  <div style={{ padding: 16, borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--line)', display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div style={{ fontSize: 13, fontWeight: 800, color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 6 }}>
                      <span>{t('acctOps.mall.deliverySecTitle')}</span>
                      <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--primary)' }}>{t('acctOps.mall.deliverySecNote')}</span>
                    </div>

                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 14 }}>
                      <div>
                        <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                          {t('acctOps.mall.fieldDelivType')}
                        </label>
                        <select
                          className="input"
                          value={editingProduct.delivery_type || 'auto_card'}
                          onChange={(e) => setEditingProduct({ ...editingProduct, delivery_type: e.target.value })}
                          style={{ width: '100%' }}
                        >
                          {DELIVERY_TYPES.map((dt) => (
                            <option key={dt.id} value={dt.id}>
                              {dt.name}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div>
                        <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                          {t('acctOps.mall.fieldPlatform')}
                        </label>
                        <input
                          type="text"
                          className="input"
                          list="platform-options"
                          value={editingProduct.platform || t('acctOps.mall.platTg')}
                          onChange={(e) => setEditingProduct({ ...editingProduct, platform: e.target.value })}
                          placeholder={t('acctOps.mall.phPlatform')}
                          style={{ width: '100%' }}
                        />
                        <datalist id="platform-options">
                          {PRESET_PLATFORM_KEYS.map((k) => (
                            <option key={k} value={t(k)} />
                          ))}
                        </datalist>
                      </div>

                      <div>
                        <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                          {t('acctOps.mall.fieldContactTg')}
                        </label>
                        <input
                          type="text"
                          className="input"
                          value={editingProduct.contact_tg || '@suimigg'}
                          onChange={(e) => setEditingProduct({ ...editingProduct, contact_tg: e.target.value })}
                          placeholder="@suimigg"
                          style={{ width: '100%' }}
                        />
                      </div>
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldDelivNote')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.delivery_note || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, delivery_note: e.target.value })}
                        placeholder={t('acctOps.mall.phDelivNote')}
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldPrice')}
                      </label>
                      <input
                        type="number"
                        step="0.01"
                        min="0"
                        className="input"
                        required
                        value={editingProduct.price_yuan}
                        onChange={(e) => setEditingProduct({ ...editingProduct, price_yuan: parseFloat(e.target.value) || 0 })}
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldOrigPrice')}
                      </label>
                      <input
                        type="number"
                        step="0.01"
                        min="0"
                        className="input"
                        value={editingProduct.original_price || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, original_price: parseFloat(e.target.value) || 0 })}
                        placeholder="299.00"
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldSalesText')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.sales_text || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, sales_text: e.target.value })}
                        placeholder={t('acctOps.mall.phSalesText')}
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldCategory')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.category || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, category: e.target.value })}
                        placeholder={t('acctOps.mall.phCategory')}
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldCoverUrl')}
                      </label>
                      <input
                        type="url"
                        className="input"
                        value={editingProduct.cover || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, cover: e.target.value })}
                        placeholder="https://images.unsplash.com/..."
                        style={{ width: '100%' }}
                      />
                      {editingProduct.cover && (
                        <div style={{ marginTop: 8 }}>
                          <img
                            src={editingProduct.cover}
                            alt={t('acctOps.mall.coverAlt')}
                            style={{ width: 64, height: 64, objectFit: 'cover', borderRadius: 8, border: '1px solid var(--line)' }}
                          />
                        </div>
                      )}
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldDetailUrl')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.detail_url || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, detail_url: e.target.value })}
                        placeholder={t('acctOps.mall.phDetailUrl')}
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldShopName')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.shop_name || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, shop_name: e.target.value })}
                        placeholder={t('acctOps.mall.phShopName')}
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldTierTag')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.tier_tag || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, tier_tag: e.target.value })}
                        placeholder={t('acctOps.mall.phTierTag')}
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldStockState')}
                      </label>
                      <select
                        className="input"
                        value={editingProduct.stock_state || ACCOUNT_OPS_DICT.zh['acctOps.mall.stockNormal']}
                        onChange={(e) => setEditingProduct({ ...editingProduct, stock_state: e.target.value })}
                        style={{ width: '100%' }}
                      >
                        <option value={ACCOUNT_OPS_DICT.zh['acctOps.mall.stockNormal']}>{t('acctOps.mall.stockNormal')}</option>
                        <option value={ACCOUNT_OPS_DICT.zh['acctOps.mall.stockAutoCard']}>{t('acctOps.mall.stockAutoCard')}</option>
                        <option value={ACCOUNT_OPS_DICT.zh['acctOps.mall.stockFast']}>{t('acctOps.mall.stockFast')}</option>
                        <option value={ACCOUNT_OPS_DICT.zh['acctOps.mall.stockFlash']}>{t('acctOps.mall.stockFlash')}</option>
                        <option value={ACCOUNT_OPS_DICT.zh['acctOps.mall.stockRestock']}>{t('acctOps.mall.stockRestock')}</option>
                      </select>
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.fieldSortOrder')}
                      </label>
                      <input
                        type="number"
                        className="input"
                        value={editingProduct.sort_order || 0}
                        onChange={(e) => setEditingProduct({ ...editingProduct, sort_order: parseInt(e.target.value, 10) || 0 })}
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'flex', gap: 24, padding: '8px 0' }}>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}>
                      <input
                        type="checkbox"
                        checked={Boolean(editingProduct.is_pinned)}
                        onChange={(e) => setEditingProduct({ ...editingProduct, is_pinned: e.target.checked ? 1 : 0 })}
                      />
                      {t('acctOps.mall.chkPinned')}
                    </label>

                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}>
                      <input
                        type="checkbox"
                        checked={Boolean(editingProduct.enabled)}
                        onChange={(e) => setEditingProduct({ ...editingProduct, enabled: e.target.checked ? 1 : 0 })}
                      />
                      {t('acctOps.mall.chkEnabled')}
                    </label>
                  </div>

                  <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 12, marginTop: 8 }}>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => setIsEditingFormOpen(false)}
                      disabled={savingProduct}
                    >
                      {t('acctOps.users.cancel')}
                    </button>
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={savingProduct}
                      style={{ padding: '8px 24px', fontWeight: 700 }}
                    >
                      {savingProduct ? t('acctOps.users.saving') : t('acctOps.mall.saveProdBtn')}
                    </button>
                  </div>
                </form>
              ) : (
                /* 商品列表视图 */
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
                    <div>
                      <h4 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
                        {t('acctOps.mall.listedTitle', { n: products.length })}
                      </h4>
                      <p style={{ margin: '2px 0 0', fontSize: 12, color: 'var(--fg2)' }}>
                        {t('acctOps.mall.listedSub')}
                      </p>
                    </div>
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => handleOpenProductForm()}
                      style={{ fontWeight: 700 }}
                    >
                      {t('acctOps.mall.addNewBtn')}
                    </button>
                  </div>

                  {loadingProducts ? (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>{t('acctOps.mall.loadingProds')}</div>
                  ) : products.length === 0 ? (
                    <div
                      style={{
                        padding: 48,
                        textAlign: 'center',
                        border: '1px dashed var(--line)',
                        borderRadius: 12,
                        color: 'var(--fg2)',
                      }}
                    >
                      <div style={{ fontSize: 32, marginBottom: 8 }}>📦</div>
                      <p style={{ margin: 0, fontSize: 14 }}>{t('acctOps.mall.emptyProds')}</p>
                    </div>
                  ) : (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                      {products.map((p) => {
                        const isPinned = Boolean(p.is_pinned)
                        const isEnabled = Boolean(p.enabled)
                        const dtBadge = DELIVERY_TYPES.find((d) => d.id === p.delivery_type)?.badge || p.delivery_type || t('acctOps.promote.defaultDeliveryBadge')
                        return (
                          <div
                            key={p.id}
                            style={{
                              padding: 12,
                              borderRadius: 12,
                              border: '1px solid var(--line)',
                              background: 'var(--bg2)',
                              display: 'flex',
                              alignItems: 'center',
                              justifyContent: 'space-between',
                              gap: 16,
                              flexWrap: 'wrap',
                            }}
                          >
                            <div style={{ display: 'flex', alignItems: 'center', gap: 12, flex: 1, minWidth: 260 }}>
                              <img
                                src={p.cover || 'https://images.unsplash.com/photo-1590658268037-6bf12165a8df?w=120&q=80'}
                                alt={p.title}
                                style={{ width: 52, height: 52, objectFit: 'cover', borderRadius: 8, flexShrink: 0 }}
                              />
                              <div>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                  <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: 'rgba(59, 130, 246, 0.15)', color: 'var(--primary)', fontWeight: 700 }}>
                                    {p.tier_tag || t('acctOps.mall.selfTagShort')}
                                  </span>
                                  <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: 'rgba(14, 165, 233, 0.15)', color: '#0284c7', fontWeight: 700 }}>
                                    {dtBadge}
                                  </span>
                                  <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: 'rgba(168, 85, 247, 0.15)', color: '#9333ea', fontWeight: 600 }}>
                                    {p.platform || t('acctOps.promote.defaultPlatform')}
                                  </span>
                                  {isPinned && (
                                    <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: 'rgba(234, 179, 8, 0.2)', color: '#ca8a04', fontWeight: 700 }}>
                                      {t('acctOps.mall.pinnedShort')}
                                    </span>
                                  )}
                                  <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: isEnabled ? 'rgba(34, 197, 94, 0.15)' : 'rgba(100, 116, 139, 0.2)', color: isEnabled ? '#16a34a' : 'var(--fg2)', fontWeight: 600 }}>
                                    {isEnabled ? t('acctOps.mall.onSale') : t('acctOps.mall.offShelf')}
                                  </span>
                                </div>

                                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)', marginTop: 4 }}>
                                  {p.title}
                                </div>
                                <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 2 }}>
                                  ¥<strong style={{ color: '#ef4444', fontSize: 14 }}>{p.price_yuan.toFixed(2)}</strong>
                                  {p.original_price ? (
                                    <span style={{ textDecoration: 'line-through', marginLeft: 8, fontSize: 11 }}>
                                      ¥{p.original_price.toFixed(2)}
                                    </span>
                                  ) : null}
                                  <span style={{ marginLeft: 12 }}>{p.shop_name}</span>
                                  <span style={{ marginLeft: 12, color: '#0284c7' }}>TG: {p.contact_tg || '@suimigg'}</span>
                                </div>
                              </div>
                            </div>

                            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => handleToggleProductState(p, 'is_pinned')}
                                title={t('acctOps.mall.togglePinTitle')}
                              >
                                {isPinned ? t('acctOps.mall.unpin') : t('acctOps.mall.pin')}
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => handleToggleProductState(p, 'enabled')}
                                title={t('acctOps.mall.toggleShelfTitle')}
                              >
                                {isEnabled ? t('acctOps.mall.takeDown') : t('acctOps.mall.putUp')}
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                onClick={() => handleOpenProductForm(p)}
                              >
                                {t('acctOps.mall.editBtn')}
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                style={{ color: '#ef4444' }}
                                onClick={() => handleDeleteProduct(p.id)}
                              >
                                🗑️
                              </button>
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* TAB 2: 全局总开关与 TG 客服配置 */}
          {activeTab === 'config' && (
            <form onSubmit={handleSaveConfig} style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
              {/* 总开关卡片 */}
              <div
                style={{
                  padding: 20,
                  borderRadius: 14,
                  background: mallConfig.mall_enabled ? 'rgba(34, 197, 94, 0.08)' : 'rgba(239, 68, 68, 0.08)',
                  border: `1px solid ${mallConfig.mall_enabled ? 'rgba(34, 197, 94, 0.3)' : 'rgba(239, 68, 68, 0.3)'}`,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 16,
                  flexWrap: 'wrap',
                }}
              >
                <div>
                  <h4 style={{ margin: 0, fontSize: 16, fontWeight: 800, color: 'var(--fg)' }}>
                    {mallConfig.mall_enabled ? t('acctOps.mall.cfgOnTitle') : t('acctOps.mall.cfgOffTitle')}
                  </h4>
                  <p style={{ margin: '4px 0 0', fontSize: 12, color: 'var(--fg2)', maxWidth: 540 }}>
                    {mallConfig.mall_enabled
                      ? t('acctOps.mall.cfgOnDesc')
                      : t('acctOps.mall.cfgOffDesc')}
                  </p>
                </div>

                <button
                  type="button"
                  className={`btn ${mallConfig.mall_enabled ? 'btn-danger' : 'btn-primary'}`}
                  onClick={() => setMallConfig({ ...mallConfig, mall_enabled: !mallConfig.mall_enabled })}
                  style={{ fontWeight: 800, padding: '8px 20px' }}
                >
                  {mallConfig.mall_enabled ? t('acctOps.mall.disableNowBtn') : t('acctOps.mall.enableNowBtn')}
                </button>
              </div>

              {/* Telegram 客服与扫码配置 */}
              <div style={{ padding: 20, borderRadius: 14, background: 'var(--bg2)', border: '1px solid var(--line)', display: 'flex', flexDirection: 'column', gap: 16 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <span style={{ fontSize: 22 }}>✈️</span>
                  <div>
                    <h4 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: 'var(--fg)' }}>
                      {t('acctOps.mall.tgCfgTitle')}
                    </h4>
                    <span style={{ fontSize: 11, color: 'var(--fg2)' }}>
                      {t('acctOps.mall.tgCfgSub')}
                    </span>
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.tgHandleLabel')}
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={mallConfig.contact_tg}
                      onChange={(e) => setMallConfig({ ...mallConfig, contact_tg: e.target.value })}
                      placeholder="@suimigg"
                      style={{ width: '100%' }}
                    />
                  </div>

                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.tgLinkLabel')}
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={mallConfig.contact_tg_url}
                      onChange={(e) => setMallConfig({ ...mallConfig, contact_tg_url: e.target.value })}
                      placeholder="https://t.me/suimigg"
                      style={{ width: '100%' }}
                    />
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.tgQrLabel')}
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={mallConfig.contact_qr}
                      onChange={(e) => setMallConfig({ ...mallConfig, contact_qr: e.target.value })}
                      placeholder="/tg_suimigg_qr.jpg"
                      style={{ width: '100%' }}
                    />
                  </div>

                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.noticeLabel')}
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={mallConfig.notice || ''}
                      onChange={(e) => setMallConfig({ ...mallConfig, notice: e.target.value })}
                      placeholder={t('acctOps.mall.phNotice')}
                      style={{ width: '100%' }}
                    />
                  </div>
                </div>

                {/* 实时扫码图预览 */}
                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg2)', display: 'block', marginBottom: 8 }}>
                    {t('acctOps.mall.tgPreviewTitle')}
                  </label>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 20 }}>
                    <div style={{ width: 140, borderRadius: 14, overflow: 'hidden', border: '1px solid var(--line)', background: '#fff', boxShadow: '0 4px 12px rgba(0,0,0,0.1)' }}>
                      <img
                        src={mallConfig.contact_qr}
                        alt={t('acctOps.mall.qrAlt')}
                        style={{ width: '100%', height: 'auto', display: 'block' }}
                      />
                    </div>
                    <div style={{ fontSize: 13, color: 'var(--fg)', lineHeight: 1.6 }}>
                      <div>{t('acctOps.mall.tgCardLoaded')}<strong style={{ color: '#0ea5e9' }}>{mallConfig.contact_tg}</strong></div>
                      <div style={{ color: 'var(--fg2)', fontSize: 12 }}>{t('acctOps.mall.directLinkPrefix')}<code>{mallConfig.contact_tg_url}</code></div>
                      <div style={{ color: '#16a34a', fontSize: 12, marginTop: 4 }}>{t('acctOps.mall.tgCardHint')}</div>
                    </div>
                  </div>
                </div>
              </div>

              {/* 联动开关 */}
              <div style={{ padding: 16, borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}>
                  <input
                    type="checkbox"
                    checked={Boolean(mallConfig.show_cart_banner)}
                    onChange={(e) => setMallConfig({ ...mallConfig, show_cart_banner: e.target.checked })}
                  />
                  {t('acctOps.mall.showCartBannerChk')}
                </label>
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 12 }}>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={savingConfig}
                  style={{ padding: '8px 24px', fontWeight: 700 }}
                >
                  {savingConfig ? t('acctOps.users.saving') : t('acctOps.mall.saveGlobalBtn')}
                </button>
              </div>
            </form>
          )}

          {/* TAB 3: 商业广告展位配置 */}
          {activeTab === 'ads' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
              <div>
                <label style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', display: 'block', marginBottom: 8 }}>
                  {t('acctOps.mall.selectSlotTitle')}
                </label>
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                  {PRESET_SLOTS.map((s) => {
                    const isSelected = selectedSlotId === s.id
                    return (
                      <button
                        key={s.id}
                        type="button"
                        onClick={() => handleSlotSelect(s.id)}
                        className={`btn btn-sm ${isSelected ? 'btn-primary' : ''}`}
                        style={{ fontWeight: 600 }}
                      >
                        {s.name}
                      </button>
                    )
                  })}
                </div>
              </div>

              {/* 实时预览 */}
              <div>
                <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg2)', display: 'block', marginBottom: 6 }}>
                  {t('acctOps.mall.adPreviewTitle')}
                </label>
                <div
                  style={{
                    borderRadius: 14,
                    overflow: 'hidden',
                    border: '1px solid var(--line)',
                    background: adForm.image_url
                      ? `linear-gradient(135deg, rgba(15, 23, 42, 0.88) 0%, rgba(30, 41, 59, 0.72) 100%), url(${adForm.image_url}) center/cover no-repeat`
                      : 'linear-gradient(135deg, #1e293b 0%, #0f172a 100%)',
                    color: '#fff',
                    padding: '20px 28px',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 16,
                  }}
                >
                  <div style={{ flex: 1, minWidth: 240 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                      <span
                        style={{
                          padding: '2px 8px',
                          borderRadius: 6,
                          fontSize: 11,
                          fontWeight: 800,
                          background: 'linear-gradient(90deg, #f59e0b 0%, #ef4444 100%)',
                          color: '#fff',
                        }}
                      >
                        {adForm.badge || t('acctOps.adBanner.defaultBadge')}
                      </span>
                      <span style={{ fontSize: 11, opacity: 0.7 }}>{t('acctOps.adBanner.officialPick')}</span>
                    </div>
                    <h3 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: '#ffffff' }}>
                      {adForm.title || t('acctOps.mall.adTitlePlaceholder')}
                    </h3>
                    <p style={{ margin: '6px 0 0', fontSize: 12, color: 'rgba(255, 255, 255, 0.85)' }}>
                      {adForm.subtitle || t('acctOps.mall.adSubPlaceholder')}
                    </p>
                  </div>

                  <button
                    type="button"
                    style={{
                      background: 'linear-gradient(135deg, #3b82f6 0%, #2563eb 100%)',
                      color: '#ffffff',
                      border: 'none',
                      padding: '8px 18px',
                      borderRadius: 8,
                      fontSize: 13,
                      fontWeight: 700,
                      cursor: 'pointer',
                    }}
                  >
                    {adForm.button_text || t('acctOps.adBanner.defaultCta')}
                  </button>
                </div>
              </div>

              {/* 广告配置表单 */}
              <form onSubmit={handleSaveAd} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.slotIdLabel')}
                    </label>
                    <input
                      type="text"
                      className="input"
                      required
                      value={adForm.slot_id}
                      onChange={(e) => setAdForm({ ...adForm, slot_id: e.target.value })}
                      style={{ width: '100%' }}
                    />
                  </div>

                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.adBadgeLabel')}
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={adForm.badge || ''}
                      onChange={(e) => setAdForm({ ...adForm, badge: e.target.value })}
                      placeholder={t('acctOps.mall.phAdBadge')}
                      style={{ width: '100%' }}
                    />
                  </div>
                </div>

                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                    {t('acctOps.mall.adTitleLabel')}
                  </label>
                  <input
                    type="text"
                    className="input"
                    required
                    value={adForm.title}
                    onChange={(e) => setAdForm({ ...adForm, title: e.target.value })}
                    placeholder={t('acctOps.mall.phAdTitle')}
                    style={{ width: '100%' }}
                  />
                </div>

                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                    {t('acctOps.mall.adSubLabel')}
                  </label>
                  <input
                    type="text"
                    className="input"
                    value={adForm.subtitle || ''}
                    onChange={(e) => setAdForm({ ...adForm, subtitle: e.target.value })}
                    placeholder={t('acctOps.mall.phAdSub')}
                    style={{ width: '100%' }}
                  />
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.adImgLabel')}
                    </label>
                    <input
                      type="url"
                      className="input"
                      value={adForm.image_url || ''}
                      onChange={(e) => setAdForm({ ...adForm, image_url: e.target.value })}
                      placeholder="https://images.unsplash.com/..."
                      style={{ width: '100%' }}
                    />
                  </div>

                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.adLinkLabel')}
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={adForm.link_url || ''}
                      onChange={(e) => setAdForm({ ...adForm, link_url: e.target.value })}
                      placeholder={t('acctOps.mall.phAdLink')}
                      style={{ width: '100%' }}
                    />
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      {t('acctOps.mall.adCtaLabel')}
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={adForm.button_text || ''}
                      onChange={(e) => setAdForm({ ...adForm, button_text: e.target.value })}
                      placeholder={t('acctOps.adBanner.defaultCta')}
                      style={{ width: '100%' }}
                    />
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', paddingTop: 24 }}>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}>
                      <input
                        type="checkbox"
                        checked={Boolean(adForm.enabled)}
                        onChange={(e) => setAdForm({ ...adForm, enabled: e.target.checked ? 1 : 0 })}
                      />
                      {t('acctOps.mall.adEnableChk')}
                    </label>
                  </div>
                </div>

                <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 12, marginTop: 8 }}>
                  <button
                    type="submit"
                    className="btn btn-primary"
                    disabled={savingAd}
                    style={{ padding: '8px 24px', fontWeight: 700 }}
                  >
                    {savingAd ? t('acctOps.users.saving') : t('acctOps.mall.saveAdBtn')}
                  </button>
                </div>
              </form>
            </div>
          )}

          {/* TAB 4: 指定商家对接 (16688 插件模式) */}
          {activeTab === 'merchant_16688' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
              {/* 插件模式标识与官方说明横幅 */}
              <div
                style={{
                  padding: '18px 24px',
                  borderRadius: 14,
                  background: 'linear-gradient(135deg, rgba(52, 109, 219, 0.12) 0%, rgba(59, 130, 246, 0.05) 100%)',
                  border: '1px solid rgba(52, 109, 219, 0.25)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 16,
                }}
              >
                <div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 4 }}>
                    <span style={{ fontSize: 24 }}>🔌</span>
                    <h4 style={{ margin: 0, fontSize: 16, fontWeight: 800, color: 'var(--fg)' }}>
                      {t('acctOps.mall.m16688HeroTitle')}
                    </h4>
                    <span
                      style={{
                        padding: '2px 8px',
                        borderRadius: 6,
                        fontSize: 11,
                        fontWeight: 800,
                        background: 'rgba(52, 109, 219, 0.18)',
                        color: '#2563eb',
                      }}
                    >
                      {t('acctOps.mall.m16688PluginMeta', { name: m16688Plugin?.name || 'merchant.16688', ver: m16688Plugin?.version || 'v1.0.0' })}
                    </span>
                  </div>
                  <p style={{ margin: 0, fontSize: 12, color: 'var(--fg2)', maxWidth: 660, lineHeight: 1.5 }}>
                    {t('acctOps.mall.m16688HeroDesc')}
                  </p>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <a
                    href="https://www.16688.com.cn/api/purchase/docs/"
                    target="_blank"
                    rel="noopener noreferrer"
                    className="btn btn-sm"
                    style={{
                      background: 'rgba(52, 109, 219, 0.15)',
                      color: '#2563eb',
                      borderColor: 'rgba(52, 109, 219, 0.3)',
                      fontWeight: 700,
                      textDecoration: 'none',
                    }}
                  >
                    {t('acctOps.mall.m16688DocBtn')}
                  </a>
                </div>
              </div>

              {/* 网关与鉴权表单配置 */}
              <div
                style={{
                  padding: 20,
                  borderRadius: 14,
                  background: 'var(--bg2)',
                  border: '1px solid var(--line)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 16,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div style={{ fontSize: 14, fontWeight: 800, color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span>{t('acctOps.mall.m16688CfgTitle')}</span>
                  </div>
                  <span style={{ fontSize: 12, color: 'var(--fg2)' }}>
                    {t('acctOps.mall.m16688HmacBadge')}
                  </span>
                </div>

                <form onSubmit={handleSaveM16688} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                  <div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)' }}>
                        {t('acctOps.mall.m16688GwLabel')}
                      </label>
                      <button
                        type="button"
                        onClick={() => setM16688Config({ ...m16688Config, gateway_url: 'https://www.16688.com.cn/openApi' })}
                        style={{ background: 'none', border: 'none', color: '#2563eb', fontSize: 12, cursor: 'pointer', padding: 0 }}
                      >
                        {t('acctOps.mall.m16688FillDefault')}
                      </button>
                    </div>
                    <input
                      type="url"
                      className="input"
                      required
                      value={m16688Config.gateway_url}
                      onChange={(e) => setM16688Config({ ...m16688Config, gateway_url: e.target.value })}
                      placeholder="https://www.16688.com.cn/openApi"
                      style={{ width: '100%' }}
                    />
                    <span style={{ fontSize: 11, color: 'var(--fg2)', marginTop: 4, display: 'block' }}>
                      {t('acctOps.mall.m16688GwHint')}
                    </span>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        {t('acctOps.mall.m16688AppIdLabel')}
                      </label>
                      <input
                        type="text"
                        className="input"
                        required
                        value={m16688Config.app_id}
                        onChange={(e) => setM16688Config({ ...m16688Config, app_id: e.target.value })}
                        placeholder={t('acctOps.mall.ph16688AppId')}
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                        <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)' }}>
                          {t('acctOps.mall.m16688SecretLabel')}
                        </label>
                        <button
                          type="button"
                          onClick={() => setShowSecret(!showSecret)}
                          style={{ background: 'none', border: 'none', color: 'var(--fg2)', fontSize: 11, cursor: 'pointer', padding: 0 }}
                        >
                          {showSecret ? t('acctOps.mall.hideSecret') : t('acctOps.mall.showSecret')}
                        </button>
                      </div>
                      <input
                        type={showSecret ? 'text' : 'password'}
                        className="input"
                        required
                        value={m16688Config.secret}
                        onChange={(e) => setM16688Config({ ...m16688Config, secret: e.target.value })}
                        placeholder={t('acctOps.mall.ph16688Secret')}
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12, paddingTop: 6 }}>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}>
                      <input
                        type="checkbox"
                        checked={Boolean(m16688Config.enabled)}
                        onChange={(e) => setM16688Config({ ...m16688Config, enabled: e.target.checked })}
                      />
                      {t('acctOps.mall.m16688EnableChk')}
                    </label>

                    <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={handleTest16688}
                        disabled={testing16688 || !m16688Config.app_id || !m16688Config.secret}
                        title={t('acctOps.mall.testConnTitle')}
                        style={{ fontWeight: 700 }}
                      >
                        {testing16688 ? t('acctOps.mall.probingBtn') : t('acctOps.mall.testConnBtn')}
                      </button>

                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={handleCheckBalance}
                        disabled={checkingBalance || !m16688Config.app_id || !m16688Config.secret}
                        title={t('acctOps.mall.checkBalTitle')}
                        style={{ fontWeight: 700 }}
                      >
                        {checkingBalance ? t('acctOps.mall.queryingBtn') : t('acctOps.mall.checkBalBtn')}
                      </button>

                      <button
                        type="submit"
                        className="btn btn-sm btn-primary"
                        disabled={saving16688}
                        style={{ padding: '6px 20px', fontWeight: 700 }}
                      >
                        {saving16688 ? t('acctOps.users.saving') : t('acctOps.mall.save16688Btn')}
                      </button>
                    </div>
                  </div>
                </form>

                {/* 连通性探测实时反馈卡片 */}
                {testResult16688 && (
                  <div
                    style={{
                      padding: '14px 18px',
                      borderRadius: 10,
                      background: testResult16688.ok
                        ? 'rgba(34, 197, 94, 0.1)'
                        : testResult16688.reachable
                        ? 'rgba(234, 179, 8, 0.12)'
                        : 'rgba(239, 68, 68, 0.1)',
                      border: `1px solid ${
                        testResult16688.ok
                          ? 'rgba(34, 197, 94, 0.3)'
                          : testResult16688.reachable
                          ? 'rgba(234, 179, 8, 0.35)'
                          : 'rgba(239, 68, 68, 0.3)'
                      }`,
                      marginTop: 8,
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700, fontSize: 13 }}>
                        <span>
                          {testResult16688.ok
                            ? t('acctOps.mall.m16688TestOk')
                            : testResult16688.reachable
                            ? t('acctOps.mall.testWarnHeading')
                            : t('acctOps.mall.testErrHeading')}
                        </span>
                      </div>
                      {typeof testResult16688.latency_ms === 'number' && (
                        <span style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg2)' }}>
                          {t('acctOps.mall.rttLabel', { ms: testResult16688.latency_ms })}
                        </span>
                      )}
                    </div>

                    <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
                      <div><strong>{t('acctOps.mall.gwAddrLabel')}</strong><code>{testResult16688.gateway_url || m16688Config.gateway_url}</code></div>
                      <div><strong>{t('acctOps.mall.status16688Label')}</strong>code = <code>{String(testResult16688.code)}</code> | {t('acctOps.mall.msgLabel')} <strong>{testResult16688.msg || t('acctOps.mall.none')}</strong></div>
                      {!testResult16688.ok && testResult16688.reachable && (
                        <div style={{ marginTop: 4, color: '#d97706' }}>
                          {t('acctOps.mall.testHintNote')}
                        </div>
                      )}
                    </div>
                  </div>
                )}

                {/* 钱包余额展示卡片 */}
                {m16688Balance && (
                  <div
                    style={{
                      padding: '12px 18px',
                      borderRadius: 10,
                      background: 'rgba(52, 109, 219, 0.08)',
                      border: '1px solid rgba(52, 109, 219, 0.2)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                    }}
                  >
                    <div>
                      <span style={{ fontSize: 12, color: 'var(--fg2)' }}>{t('acctOps.mall.walletBalLabel')}</span>
                      <strong style={{ fontSize: 18, color: 'var(--primary)', marginLeft: 8 }}>{m16688Balance}</strong>
                    </div>
                    <span style={{ fontSize: 11, color: 'var(--fg3)' }}>{t('acctOps.mall.walletBalNote')}</span>
                  </div>
                )}
              </div>

              {/* 快速体验与自营商城货源联动 */}
              <div
                style={{
                  padding: 20,
                  borderRadius: 14,
                  background: 'var(--bg2)',
                  border: '1px solid var(--line)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 16,
                }}
              >
                <div>
                  <div style={{ fontSize: 14, fontWeight: 800, color: 'var(--fg)', marginBottom: 4 }}>
                    {t('acctOps.mall.importCardTitle')}
                  </div>
                  <p style={{ margin: 0, fontSize: 12, color: 'var(--fg2)', maxWidth: 640 }}>
                    {t('acctOps.mall.importCardDesc')}
                  </p>
                </div>

                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={handleImportSample16688}
                  style={{ fontWeight: 700 }}
                >
                  {t('acctOps.mall.importCardBtn')}
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
