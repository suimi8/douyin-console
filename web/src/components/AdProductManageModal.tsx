import { useState, useEffect, useCallback } from 'react'
import { api } from '../api'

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
  { id: '16688_auto', name: '⚡ 16688 自动代发/提卡 (Open API 直连)', badge: '⚡ 16688自动' },
  { id: 'auto_card', name: '⚡ 自动发卡 (卡密/兑换码秒发)', badge: '⚡ 自动发卡' },
  { id: 'express', name: '🚚 快递物流 (实物包邮/现货直发)', badge: '🚚 快递包邮' },
  { id: 'manual_tg', name: '✈️ TG人工交付 (一对一专属服务)', badge: '✈️ TG人工交付' },
  { id: 'download', name: '🌐 资源下载 (网盘链接/文档包)', badge: '🌐 资源下载' },
  { id: 'official', name: '📦 平台担保 (官方微店/抖店直发)', badge: '📦 官方担保' },
  { id: 'custom', name: '🛠️ 自定义发货 (特殊定制流程)', badge: '🛠️ 自定义发货' },
]

export const PRESET_PLATFORMS = [
  '16688商家供货',
  'Telegram私域',
  '抖音商城',
  '淘宝天猫',
  '官方微店',
  '自动发卡网',
  '自建独立站',
]

const PRESET_SLOTS = [
  { id: 'promote_hero_banner', name: '独立推广大厅顶部主横幅 (promote_hero_banner)' },
  { id: 'cart_top_banner', name: '直播小黄车顶部广告通栏 (cart_top_banner)' },
]

export default function AdProductManageModal({
  isOpen,
  onClose,
  initialTab = 'products',
  initialSlotId,
  onSuccess,
}: AdProductManageModalProps) {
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
      showToast('✅ 16688 商家网关与凭证配置已保存，全网实时生效！')
    } catch (err: any) {
      showToast(`保存失败: ${err.message || '未知错误'}`)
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
        showToast('🟢 16688 网关通信成功且凭证鉴权通过！')
      } else if (res?.reachable) {
        showToast(`🟡 网关正常通信 (耗时 ${res?.latency_ms}ms)，16688 提示: ${res?.msg || '未通过'}`)
      } else {
        showToast(`🔴 网关无法连接: ${res?.msg}`)
      }
    } catch (err: any) {
      setTestResult16688({ ok: false, reachable: false, msg: err.message })
      showToast(`测试请求异常: ${err.message}`)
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
        showToast(`💰 16688 商户可用余额: ¥${parseFloat(bal).toFixed(2)}`)
      } else {
        setM16688Balance('--')
        showToast(`查询余额失败: ${res?.msg || '未获取到数据'}`)
      }
    } catch (err: any) {
      showToast(`查询异常: ${err.message}`)
    } finally {
      setCheckingBalance(false)
    }
  }

  const handleImportSample16688 = async () => {
    try {
      const res = await api.post<any>('/api/merchant/16688/sync_to_mall', {
        goods_no: 'G16688_DEMO',
        title: '【16688货源】优质卡密自动代发商品 (直连16688)',
        price: 39.9,
        market_price: 89.0,
        delivery_note: '16688 开放平台直连 · 下单全自动秒级提卡',
      })
      if (res?.ok) {
        showToast('✅ 成功将 16688 供货商品上架至自营优选！')
        await loadProducts()
        if (onSuccess) onSuccess()
      }
    } catch (err: any) {
      showToast(`导入失败: ${err.message}`)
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
    badge: '商业推广',
    image_url: '',
    link_url: '',
    button_text: '了解详情 ↗',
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
      showToast('✅ 全局配置已保存并全网秒级生效！')
      window.dispatchEvent(new CustomEvent('mall:config-updated', { detail: mallConfig }))
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(`保存配置失败: ${err.message || '未知错误'}`)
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
      showToast(`加载商品失败: ${err.message || '网络异常'}`)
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
      showToast(`加载广告位失败: ${err.message || '网络异常'}`)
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
        badge: '商业推广',
        image_url: '',
        link_url: '',
        button_text: '了解详情 ↗',
        enabled: 1,
        sort_order: 0,
      })
    }
  }

  // 保存广告位
  const handleSaveAd = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!adForm.slot_id || !adForm.title) {
      showToast('广告位标识与标题为必填项')
      return
    }
    try {
      setSavingAd(true)
      await api.post('/api/ads/slots', adForm)
      showToast('✅ 广告位配置已保存并全网实时生效！')
      window.dispatchEvent(new CustomEvent('ads:refresh'))
      await loadAdSlots()
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(`保存失败: ${err.message || '未知错误'}`)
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
        sales_text: '热销中',
        cover: '',
        detail_url: '',
        shop_name: '创作者品质自营店',
        tier_tag: '👑 站长自营',
        category: '数码配件',
        stock_state: '正常在售',
        delivery_type: 'auto_card',
        delivery_note: '拍下后秒发卡密，售后咨询 TG: @suimigg',
        platform: 'Telegram私域',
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
      showToast('商品标题为必填项')
      return
    }
    try {
      setSavingProduct(true)
      await api.post('/api/self_products', editingProduct)
      showToast('✅ 商品信息保存成功！')
      setIsEditingFormOpen(false)
      setEditingProduct(null)
      await loadProducts()
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(`保存商品失败: ${err.message || '未知错误'}`)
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
      showToast(`✅ 商品状态已更新`)
      await loadProducts()
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(`更新失败: ${err.message || '未知错误'}`)
    }
  }

  // 删除商品
  const handleDeleteProduct = async (id?: number) => {
    if (!id) return
    if (!window.confirm('确定要彻底删除该自营商品吗？此操作无法撤销。')) return
    try {
      await api.delete(`/api/self_products/${id}`)
      showToast('✅ 商品已成功删除')
      await loadProducts()
      if (onSuccess) onSuccess()
    } catch (err: any) {
      showToast(`删除失败: ${err.message || '未知错误'}`)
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
        zIndex: 9999,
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
                  自营商品橱窗与商业推广后台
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
                  {mallConfig.mall_enabled ? '🟢 全局功能已开启' : '🔴 全局功能已停用'}
                </span>
              </div>
              <p style={{ margin: '2px 0 0', fontSize: 12, color: 'var(--fg2)' }}>
                自定义启动/关闭此功能 · 自定义商品与各种发货方式 · 平台对接 · TG: @suimigg 扫码直达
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
                    showToast(nextState ? '🟢 自营商城功能已开启' : '🔴 自营商城功能已关闭停用')
                    window.dispatchEvent(new CustomEvent('mall:config-updated', { detail: { ...mallConfig, mall_enabled: nextState } }))
                    if (onSuccess) onSuccess()
                  })
                  .catch((err) => showToast(`切换失败: ${err.message}`))
              }}
              style={{ fontWeight: 700, fontSize: 12 }}
            >
              {mallConfig.mall_enabled ? '🔴 一键关闭此功能' : '🟢 一键启动此功能'}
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
            📦 自营商品库管理 ({products.length})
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
            ⚙️ 全局总开关与 TG 客服配置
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
            📢 商业广告展位配置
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
            <span>指定商家对接 (16688)</span>
            <span style={{
              fontSize: 10,
              padding: '1px 5px',
              borderRadius: 4,
              background: m16688Config.is_configured ? 'rgba(34, 197, 94, 0.2)' : 'rgba(239, 68, 68, 0.2)',
              color: m16688Config.is_configured ? '#16a34a' : '#ef4444',
            }}>
              {m16688Config.is_configured ? '已配置' : '待配置'}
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
                      {editingProduct.id ? `✏️ 编辑自营商品 (#${editingProduct.id})` : '➕ 上架新自营商品'}
                    </h4>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setIsEditingFormOpen(false)}
                    >
                      返回列表
                    </button>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        商品标题 *
                      </label>
                      <input
                        type="text"
                        className="input"
                        required
                        value={editingProduct.title}
                        onChange={(e) => setEditingProduct({ ...editingProduct, title: e.target.value })}
                        placeholder="例如: 【官方自营】抖音爆款多功能无线领夹麦克风"
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        一句话卖点 / 核心亮点
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.highlight || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, highlight: e.target.value })}
                        placeholder="例如: 直播带货神器 · DSP芯片降噪 · 20米稳定传输"
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  {/* 核心要求：发货方式与对接平台 */}
                  <div style={{ padding: 16, borderRadius: 12, background: 'var(--bg2)', border: '1px solid var(--line)', display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div style={{ fontSize: 13, fontWeight: 800, color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 6 }}>
                      <span>🚚 发货类型与对接平台自定义</span>
                      <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--primary)' }}>支持各种类型交付流程</span>
                    </div>

                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 14 }}>
                      <div>
                        <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                          发货方式 *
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
                          对接目标平台 *
                        </label>
                        <input
                          type="text"
                          className="input"
                          list="platform-options"
                          value={editingProduct.platform || 'Telegram私域'}
                          onChange={(e) => setEditingProduct({ ...editingProduct, platform: e.target.value })}
                          placeholder="例如: Telegram私域 / 抖音商城 / 自动发卡网"
                          style={{ width: '100%' }}
                        />
                        <datalist id="platform-options">
                          {PRESET_PLATFORMS.map((p) => (
                            <option key={p} value={p} />
                          ))}
                        </datalist>
                      </div>

                      <div>
                        <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                          客服/发货联系 Telegram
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
                        发货交付详细说明 (展示给客户)
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.delivery_note || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, delivery_note: e.target.value })}
                        placeholder="例如: 拍下后自动发卡密，如有疑问联系站长 TG: @suimigg 极速协助"
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        现售价 (元) *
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
                        原划线价 (元)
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
                        销量文案
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.sales_text || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, sales_text: e.target.value })}
                        placeholder="已售 1.2万+ 件"
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        所属品类
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.category || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, category: e.target.value })}
                        placeholder="数码配件 / 直播设备 / 知识实物"
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        主图/封面 URL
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
                            alt="封面预览"
                            style={{ width: 64, height: 64, objectFit: 'cover', borderRadius: 8, border: '1px solid var(--line)' }}
                          />
                        </div>
                      )}
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        购买/对接跳转链接 (如发卡链接、微店、淘宝，或留空直接走 TG: @suimigg)
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.detail_url || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, detail_url: e.target.value })}
                        placeholder="https://... 或 t.me/suimigg"
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        店铺/品牌名称
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.shop_name || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, shop_name: e.target.value })}
                        placeholder="创作者智造自营店"
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        标签徽章
                      </label>
                      <input
                        type="text"
                        className="input"
                        value={editingProduct.tier_tag || ''}
                        onChange={(e) => setEditingProduct({ ...editingProduct, tier_tag: e.target.value })}
                        placeholder="👑 站长自营 / ⭐ 自有主推"
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        库存状态
                      </label>
                      <select
                        className="input"
                        value={editingProduct.stock_state || '正常在售'}
                        onChange={(e) => setEditingProduct({ ...editingProduct, stock_state: e.target.value })}
                        style={{ width: '100%' }}
                      >
                        <option value="正常在售">正常在售</option>
                        <option value="自动发卡秒发">自动发卡秒发</option>
                        <option value="现货闪电发">现货闪电发</option>
                        <option value="限时秒杀">限时秒杀</option>
                        <option value="热卖补货中">热卖补货中</option>
                      </select>
                    </div>

                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        排序权重 (越小越靠前)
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
                      ⭐ 置顶主推 (大厅与联动位首屏高亮展示)
                    </label>

                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}>
                      <input
                        type="checkbox"
                        checked={Boolean(editingProduct.enabled)}
                        onChange={(e) => setEditingProduct({ ...editingProduct, enabled: e.target.checked ? 1 : 0 })}
                      />
                      ✅ 立即上架 (允许前台访客浏览购买)
                    </label>
                  </div>

                  <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 12, marginTop: 8 }}>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => setIsEditingFormOpen(false)}
                      disabled={savingProduct}
                    >
                      取消
                    </button>
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={savingProduct}
                      style={{ padding: '8px 24px', fontWeight: 700 }}
                    >
                      {savingProduct ? '保存中...' : '💾 保存商品'}
                    </button>
                  </div>
                </form>
              ) : (
                /* 商品列表视图 */
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
                    <div>
                      <h4 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
                        已录入自营商品 ({products.length})
                      </h4>
                      <p style={{ margin: '2px 0 0', fontSize: 12, color: 'var(--fg2)' }}>
                        支持各种类型发货方式（自动发卡、快递、TG人工交付、网盘下载）与全平台自定义对接
                      </p>
                    </div>
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => handleOpenProductForm()}
                      style={{ fontWeight: 700 }}
                    >
                      ➕ 上架新商品
                    </button>
                  </div>

                  {loadingProducts ? (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>加载商品中...</div>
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
                      <p style={{ margin: 0, fontSize: 14 }}>自营商品库为空，立即点击上方按钮上架您的第一件商品！</p>
                    </div>
                  ) : (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                      {products.map((p) => {
                        const isPinned = Boolean(p.is_pinned)
                        const isEnabled = Boolean(p.enabled)
                        const dtBadge = DELIVERY_TYPES.find((d) => d.id === p.delivery_type)?.badge || p.delivery_type || '🚚 快递包邮'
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
                                    {p.tier_tag || '👑 自营'}
                                  </span>
                                  <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: 'rgba(14, 165, 233, 0.15)', color: '#0284c7', fontWeight: 700 }}>
                                    {dtBadge}
                                  </span>
                                  <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: 'rgba(168, 85, 247, 0.15)', color: '#9333ea', fontWeight: 600 }}>
                                    {p.platform || 'Telegram私域'}
                                  </span>
                                  {isPinned && (
                                    <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: 'rgba(234, 179, 8, 0.2)', color: '#ca8a04', fontWeight: 700 }}>
                                      ⭐ 置顶
                                    </span>
                                  )}
                                  <span style={{ fontSize: 11, padding: '1px 6px', borderRadius: 4, background: isEnabled ? 'rgba(34, 197, 94, 0.15)' : 'rgba(100, 116, 139, 0.2)', color: isEnabled ? '#16a34a' : 'var(--fg2)', fontWeight: 600 }}>
                                    {isEnabled ? '在售中' : '已下架'}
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
                                title="切换置顶状态"
                              >
                                {isPinned ? '取消置顶' : '置顶'}
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => handleToggleProductState(p, 'enabled')}
                                title="切换上下架状态"
                              >
                                {isEnabled ? '下架' : '上架'}
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                onClick={() => handleOpenProductForm(p)}
                              >
                                ✏️ 编辑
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
                    {mallConfig.mall_enabled ? '🟢 自营商城功能：已全面启动运行' : '🔴 自营商城功能：已全局停用关闭'}
                  </h4>
                  <p style={{ margin: '4px 0 0', fontSize: 12, color: 'var(--fg2)', maxWidth: 540 }}>
                    {mallConfig.mall_enabled
                      ? '当前普通用户可正常从左侧菜单「自营优选」进入浏览商品并扫码直达；小黄车顶部广告位正常联动。'
                      : '关闭后，前台用户将彻底隐藏导航入口，直接访问将提示“功能维护中”并引导联系 TG 站长；管理员仍可无障碍管理。'}
                  </p>
                </div>

                <button
                  type="button"
                  className={`btn ${mallConfig.mall_enabled ? 'btn-danger' : 'btn-primary'}`}
                  onClick={() => setMallConfig({ ...mallConfig, mall_enabled: !mallConfig.mall_enabled })}
                  style={{ fontWeight: 800, padding: '8px 20px' }}
                >
                  {mallConfig.mall_enabled ? '🔴 立即停用关闭' : '🟢 立即启动开启'}
                </button>
              </div>

              {/* Telegram 客服与扫码配置 */}
              <div style={{ padding: 20, borderRadius: 14, background: 'var(--bg2)', border: '1px solid var(--line)', display: 'flex', flexDirection: 'column', gap: 16 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <span style={{ fontSize: 22 }}>✈️</span>
                  <div>
                    <h4 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: 'var(--fg)' }}>
                      Telegram 商务与客服对接配置
                    </h4>
                    <span style={{ fontSize: 11, color: 'var(--fg2)' }}>
                      配置站长 TG 账号与专属扫码图，全站一键直达沟通
                    </span>
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      Telegram 用户名 (带 @)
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
                      Telegram 直达链接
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
                      Telegram 扫码名片图片地址 (支持本地与外链)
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
                      大厅顶部公告/提示 (选填)
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={mallConfig.notice || ''}
                      onChange={(e) => setMallConfig({ ...mallConfig, notice: e.target.value })}
                      placeholder="例如: 站长官方一手货源直供，支持自动发卡与各种发货方式"
                      style={{ width: '100%' }}
                    />
                  </div>
                </div>

                {/* 实时扫码图预览 */}
                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg2)', display: 'block', marginBottom: 8 }}>
                    当前生效的 Telegram 扫码名片卡片实时预览:
                  </label>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 20 }}>
                    <div style={{ width: 140, borderRadius: 14, overflow: 'hidden', border: '1px solid var(--line)', background: '#fff', boxShadow: '0 4px 12px rgba(0,0,0,0.1)' }}>
                      <img
                        src={mallConfig.contact_qr}
                        alt="TG QR Code"
                        style={{ width: '100%', height: 'auto', display: 'block' }}
                      />
                    </div>
                    <div style={{ fontSize: 13, color: 'var(--fg)', lineHeight: 1.6 }}>
                      <div>✅ 名片已加载：<strong style={{ color: '#0ea5e9' }}>{mallConfig.contact_tg}</strong></div>
                      <div style={{ color: 'var(--fg2)', fontSize: 12 }}>直达链接：<code>{mallConfig.contact_tg_url}</code></div>
                      <div style={{ color: '#16a34a', fontSize: 12, marginTop: 4 }}>前台点击「联系站长」即可自动弹出该名片与唤起按钮。</div>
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
                  🛍️ 在「直播小黄车」页面展示通栏推荐位与自营好物直通入口
                </label>
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 12 }}>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={savingConfig}
                  style={{ padding: '8px 24px', fontWeight: 700 }}
                >
                  {savingConfig ? '保存中...' : '💾 保存全局配置与总开关'}
                </button>
              </div>
            </form>
          )}

          {/* TAB 3: 商业广告展位配置 */}
          {activeTab === 'ads' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
              <div>
                <label style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', display: 'block', marginBottom: 8 }}>
                  选择需要配置的目标广告展位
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
                  广告位实时渲染效果预览:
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
                        {adForm.badge || '商业推广'}
                      </span>
                      <span style={{ fontSize: 11, opacity: 0.7 }}>官方严选 · 合作保障</span>
                    </div>
                    <h3 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: '#ffffff' }}>
                      {adForm.title || '（请录入广告位主标题）'}
                    </h3>
                    <p style={{ margin: '6px 0 0', fontSize: 12, color: 'rgba(255, 255, 255, 0.85)' }}>
                      {adForm.subtitle || '（请录入广告位辅助描述或招商口号）'}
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
                    {adForm.button_text || '了解详情 ↗'}
                  </button>
                </div>
              </div>

              {/* 广告配置表单 */}
              <form onSubmit={handleSaveAd} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      广告位标识 (slot_id) *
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
                      广告标签徽章
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={adForm.badge || ''}
                      onChange={(e) => setAdForm({ ...adForm, badge: e.target.value })}
                      placeholder="商业推广 / 官方合作 / 站长推荐"
                      style={{ width: '100%' }}
                    />
                  </div>
                </div>

                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                    广告主标题 *
                  </label>
                  <input
                    type="text"
                    className="input"
                    required
                    value={adForm.title}
                    onChange={(e) => setAdForm({ ...adForm, title: e.target.value })}
                    placeholder="例如: ✨ 站长精选推荐 · 优质商业合作与自营优品专区"
                    style={{ width: '100%' }}
                  />
                </div>

                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                    辅助宣传文案 / 业务副标题
                  </label>
                  <input
                    type="text"
                    className="input"
                    value={adForm.subtitle || ''}
                    onChange={(e) => setAdForm({ ...adForm, subtitle: e.target.value })}
                    placeholder="例如: 精选源头供应链深度对接，提供直播选品与品牌合作支持"
                    style={{ width: '100%' }}
                  />
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      横幅背景图 URL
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
                      点击跳转目标链接 (外链 https:// 或 站内 #/promote)
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={adForm.link_url || ''}
                      onChange={(e) => setAdForm({ ...adForm, link_url: e.target.value })}
                      placeholder="https://... 或 #/promote"
                      style={{ width: '100%' }}
                    />
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 16 }}>
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                      行动按钮文案
                    </label>
                    <input
                      type="text"
                      className="input"
                      value={adForm.button_text || ''}
                      onChange={(e) => setAdForm({ ...adForm, button_text: e.target.value })}
                      placeholder="了解详情 ↗"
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
                      ✅ 启用此广告展位 (对所有前台访客展示)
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
                    {savingAd ? '保存中...' : '💾 保存广告展位配置'}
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
                      16688 商家指定直连与自动供货对接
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
                      插件模式: {m16688Plugin?.name || 'merchant.16688'} ({m16688Plugin?.version || 'v1.0.0'})
                    </span>
                  </div>
                  <p style={{ margin: 0, fontSize: 12, color: 'var(--fg2)', maxWidth: 660, lineHeight: 1.5 }}>
                    基于 16688 开放平台 Open API 规范实现标准通信与 HMAC-SHA256 签名鉴权。支持在后台自由配置指定商家网关地址、app_id 与 secret，实现一键供货拉取、自动发卡与采购代发。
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
                    📖 查看 16688 Open API 文档 ↗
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
                    <span>⚙️ 16688 开放平台凭证与网关设置</span>
                  </div>
                  <span style={{ fontSize: 12, color: 'var(--fg2)' }}>
                    参数自动参与 HMAC-SHA256 签名算法
                  </span>
                </div>

                <form onSubmit={handleSaveM16688} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                  <div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)' }}>
                        网关地址 (Gateway URL) *
                      </label>
                      <button
                        type="button"
                        onClick={() => setM16688Config({ ...m16688Config, gateway_url: 'https://www.16688.com.cn/openApi' })}
                        style={{ background: 'none', border: 'none', color: '#2563eb', fontSize: 12, cursor: 'pointer', padding: 0 }}
                      >
                        填入官方默认网关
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
                      支持指定官方开放平台网关或自建反向代理/专线网关地址。
                    </span>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 16 }}>
                    <div>
                      <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'block', marginBottom: 6 }}>
                        应用 App ID (app_id) *
                      </label>
                      <input
                        type="text"
                        className="input"
                        required
                        value={m16688Config.app_id}
                        onChange={(e) => setM16688Config({ ...m16688Config, app_id: e.target.value })}
                        placeholder="例如: 16688 商户平台分配的应用 App ID"
                        style={{ width: '100%' }}
                      />
                    </div>

                    <div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                        <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)' }}>
                          签名密钥 Secret (secret) *
                        </label>
                        <button
                          type="button"
                          onClick={() => setShowSecret(!showSecret)}
                          style={{ background: 'none', border: 'none', color: 'var(--fg2)', fontSize: 11, cursor: 'pointer', padding: 0 }}
                        >
                          {showSecret ? '🙈 隐藏密钥' : '👁️ 显示密钥'}
                        </button>
                      </div>
                      <input
                        type={showSecret ? 'text' : 'password'}
                        className="input"
                        required
                        value={m16688Config.secret}
                        onChange={(e) => setM16688Config({ ...m16688Config, secret: e.target.value })}
                        placeholder="例如: 16688 商户平台分配的 Secret 密钥"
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
                      ✅ 启用 16688 指定商家对接服务（允许自营商城商品绑定 16688 自动发货与货源对接）
                    </label>

                    <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={handleTest16688}
                        disabled={testing16688 || !m16688Config.app_id || !m16688Config.secret}
                        title="发起真实网关请求与 HMAC 签名验证"
                        style={{ fontWeight: 700 }}
                      >
                        {testing16688 ? '⏳ 探测中...' : '🔌 测试 API 连通性'}
                      </button>

                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={handleCheckBalance}
                        disabled={checkingBalance || !m16688Config.app_id || !m16688Config.secret}
                        title="查询商户在 16688 平台的运营钱包余额"
                        style={{ fontWeight: 700 }}
                      >
                        {checkingBalance ? '⏳ 查询中...' : '💰 查询商户余额'}
                      </button>

                      <button
                        type="submit"
                        className="btn btn-sm btn-primary"
                        disabled={saving16688}
                        style={{ padding: '6px 20px', fontWeight: 700 }}
                      >
                        {saving16688 ? '保存中...' : '💾 保存商家配置'}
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
                            ? '🟢 16688 网关通信成功且凭证鉴权通过！'
                            : testResult16688.reachable
                            ? '🟡 网关通信正常 · 16688 服务端返回响应'
                            : '🔴 网关无法连接'}
                        </span>
                      </div>
                      {typeof testResult16688.latency_ms === 'number' && (
                        <span style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg2)' }}>
                          ⚡ 往返延迟: {testResult16688.latency_ms} ms
                        </span>
                      )}
                    </div>

                    <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
                      <div><strong>网关地址：</strong><code>{testResult16688.gateway_url || m16688Config.gateway_url}</code></div>
                      <div><strong>16688 状态：</strong>code = <code>{String(testResult16688.code)}</code> | 提示: <strong>{testResult16688.msg || '无'}</strong></div>
                      {!testResult16688.ok && testResult16688.reachable && (
                        <div style={{ marginTop: 4, color: '#d97706' }}>
                          💡 提示：网关已成功连通并接收到 HMAC-SHA256 签名，服务端返回了上述业务提示。待您在 16688 开放平台申请到正式可用的 app_id 与 secret 后填入即可直接正式运行。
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
                      <span style={{ fontSize: 12, color: 'var(--fg2)' }}>16688 商户平台运营钱包余额：</span>
                      <strong style={{ fontSize: 18, color: 'var(--primary)', marginLeft: 8 }}>{m16688Balance}</strong>
                    </div>
                    <span style={{ fontSize: 11, color: 'var(--fg3)' }}>用于货源采购与自动发卡扣款</span>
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
                    📦 16688 货源商品一键导入自营优选
                  </div>
                  <p style={{ margin: 0, fontSize: 12, color: 'var(--fg2)', maxWidth: 640 }}>
                    自动将 16688 指定供货商品上架到平台的「🛍️ 自营优选」大厅中，发货方式将自动绑定为 <code>⚡ 16688 自动发卡/提卡</code>，平台标识为 <code>16688商家供货</code>。
                  </p>
                </div>

                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={handleImportSample16688}
                  style={{ fontWeight: 700 }}
                >
                  ➕ 一键上架 16688 供货商品
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
