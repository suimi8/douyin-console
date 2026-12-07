import { useState, useEffect, useMemo, useCallback } from 'react'
import QRCode from 'qrcode'
import { api } from '../api'
import { usePermissions } from '../hooks/usePermissions'
import AdBanner from '../components/AdBanner'
import AdProductManageModal, {
  DELIVERY_TYPES,
  type SelfProductItem,
  type MallConfig,
} from '../components/AdProductManageModal'
import TgContactModal from '../components/TgContactModal'
import { safeExternalUrl } from '../lib/safeUrl'

const CATEGORIES = ['全部', '👑 站长自营', '数码配件', '直播设备', '知识实物', '达人选品']

export default function PromoteCenter() {
  const { isAdmin } = usePermissions()

  // 商城全局配置与总开关
  const [mallConfig, setMallConfig] = useState<MallConfig>({
    mall_enabled: true,
    contact_tg: '@suimigg',
    contact_tg_url: 'https://t.me/suimigg',
    contact_qr: '/tg_suimigg_qr.jpg',
    show_cart_banner: true,
    show_hero_banner: true,
    notice: '',
  })

  // 商品数据与状态
  const [products, setProducts] = useState<SelfProductItem[]>([])
  const [loading, setLoading] = useState<boolean>(true)
  const [selectedCategory, setSelectedCategory] = useState<string>('全部')
  const [searchKw, setSearchKw] = useState<string>('')

  // 管理后台弹窗
  const [manageModalOpen, setManageModalOpen] = useState<boolean>(false)
  const [manageTab, setManageTab] = useState<'products' | 'ads' | 'config' | 'merchant_16688'>('products')
  const [targetSlotId, setTargetSlotId] = useState<string>('promote_hero_banner')

  // Telegram 联系弹窗
  const [tgModalOpen, setTgModalOpen] = useState<boolean>(false)
  const [tgModalContext, setTgModalContext] = useState<string>('')

  // 手机扫码弹窗
  const [qrModalItem, setQrModalItem] = useState<SelfProductItem | null>(null)
  const [qrCodeDataUrl, setQrCodeDataUrl] = useState<string>('')

  // 商品详情透视弹窗
  const [detailItem, setDetailItem] = useState<SelfProductItem | null>(null)

  // 复制反馈
  const [copiedId, setCopiedId] = useState<number | null>(null)

  // 加载全局配置
  const fetchConfig = useCallback(async () => {
    try {
      const res = await api.get<{ ok: boolean; config: MallConfig }>('/api/mall/config')
      if (res && res.config) {
        setMallConfig(res.config)
      }
    } catch {
      // 容错
    }
  }, [])

  // 加载自营商品
  const fetchProducts = useCallback(async () => {
    try {
      setLoading(true)
      const res = await api.get<{
        ok: boolean
        products: SelfProductItem[]
        mall_enabled?: boolean
        config?: MallConfig
      }>(`/api/self_products?include_all=${isAdmin ? 'true' : 'false'}&limit=100`)

      if (res) {
        if (res.config) setMallConfig(res.config)
        if (res.products) setProducts(res.products)
      }
    } catch {
      // 容错降级
    } finally {
      setLoading(false)
    }
  }, [isAdmin])

  useEffect(() => {
    fetchConfig()
    fetchProducts()

    const handleConfigUpdate = (e: any) => {
      if (e.detail) setMallConfig(e.detail)
      fetchProducts()
    }
    window.addEventListener('mall:config-updated', handleConfigUpdate)
    return () => window.removeEventListener('mall:config-updated', handleConfigUpdate)
  }, [fetchConfig, fetchProducts])

  // 打开手机扫码弹窗
  const handleOpenQrModal = async (prod: SelfProductItem) => {
    setQrModalItem(prod)
    const targetUrl = prod.detail_url || mallConfig.contact_tg_url || window.location.href
    try {
      const url = await QRCode.toDataURL(targetUrl, {
        width: 240,
        margin: 1,
        color: { dark: '#000000', light: '#ffffff' },
      })
      setQrCodeDataUrl(url)
    } catch {
      setQrCodeDataUrl('')
    }
  }

  // 打开 Telegram 联系弹窗
  const handleOpenTgModal = (contextTitle?: string) => {
    setTgModalContext(contextTitle || '')
    setTgModalOpen(true)
  }

  // 复制商品链接
  const handleCopyLink = (prod: SelfProductItem) => {
    const url = prod.detail_url || mallConfig.contact_tg_url || window.location.href
    navigator.clipboard.writeText(url)
    if (prod.id) {
      setCopiedId(prod.id)
      setTimeout(() => setCopiedId(null), 2000)
    }
  }

  // 快速切换全局功能启用/停用 (管理员)
  const handleToggleMallMaster = async () => {
    const nextState = !mallConfig.mall_enabled
    try {
      await api.post('/api/mall/config', { mall_enabled: nextState })
      setMallConfig((prev) => ({ ...prev, mall_enabled: nextState }))
      fetchProducts()
      window.dispatchEvent(
        new CustomEvent('mall:config-updated', {
          detail: { ...mallConfig, mall_enabled: nextState },
        })
      )
    } catch {
      // ignore
    }
  }

  // 筛选与搜索
  const filteredProducts = useMemo(() => {
    return products.filter((p) => {
      // 普通用户只看 enabled
      if (!isAdmin && !p.enabled) return false

      // 分类筛选
      if (selectedCategory !== '全部') {
        if (selectedCategory === '👑 站长自营') {
          if (!p.tier_tag?.includes('自营')) return false
        } else if (p.category !== selectedCategory) {
          return false
        }
      }

      // 关键词搜索
      if (searchKw.trim()) {
        const kw = searchKw.trim().toLowerCase()
        const titleMatch = p.title.toLowerCase().includes(kw)
        const highlightMatch = p.highlight?.toLowerCase().includes(kw)
        const shopMatch = p.shop_name?.toLowerCase().includes(kw)
        const platformMatch = p.platform?.toLowerCase().includes(kw)
        if (!titleMatch && !highlightMatch && !shopMatch && !platformMatch) return false
      }

      return true
    })
  }, [products, isAdmin, selectedCategory, searchKw])

  // 打开管理面板
  const handleOpenManage = (tab: 'products' | 'ads' | 'config' | 'merchant_16688', slotId?: string) => {
    setManageTab(tab)
    if (slotId) setTargetSlotId(slotId)
    setManageModalOpen(true)
  }

  // 状态：如果全局关闭且非管理员，展示维护提示
  if (!mallConfig.mall_enabled && !isAdmin && !loading) {
    return (
      <div
        className="card"
        style={{
          padding: '60px 32px',
          textAlign: 'center',
          borderRadius: 20,
          background: 'var(--bg)',
          border: '1px solid var(--line)',
          maxWidth: 680,
          margin: '40px auto',
        }}
      >
        <div style={{ fontSize: 48, marginBottom: 16 }}>🛍️</div>
        <h2 style={{ margin: '0 0 8px', fontSize: 22, fontWeight: 900, color: 'var(--fg)' }}>
          自营优选功能暂未开启或正在维护中
        </h2>
        <p style={{ margin: '0 0 24px', fontSize: 14, color: 'var(--fg2)', lineHeight: 1.6 }}>
          平台自营商城正在进行选品升级与供应链维护。如有商务推广、一手货源采购或自营商品对接需求，
          欢迎直接联系站长 Telegram 专属客服！
        </p>

        <div style={{ display: 'flex', justifyContent: 'center', gap: 12 }}>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => handleOpenTgModal('平台业务咨询')}
            style={{
              padding: '10px 24px',
              fontSize: 14,
              fontWeight: 700,
              background: 'linear-gradient(135deg, #0ea5e9 0%, #0284c7 100%)',
              borderColor: '#0284c7',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 8,
            }}
          >
            ✈️ 联系站长 Telegram ({mallConfig.contact_tg})
          </button>
        </div>

        {/* Telegram Contact Modal */}
        <TgContactModal
          isOpen={tgModalOpen}
          onClose={() => setTgModalOpen(false)}
          contactTg={mallConfig.contact_tg}
          qrUrl={mallConfig.contact_qr}
          productTitle={tgModalContext}
        />
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 24, paddingBottom: 40 }}>
      {/* 管理员停用警告条 */}
      {!mallConfig.mall_enabled && isAdmin && (
        <div
          style={{
            padding: '12px 20px',
            borderRadius: 12,
            background: 'rgba(239, 68, 68, 0.1)',
            border: '1px solid rgba(239, 68, 68, 0.3)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 12,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ fontSize: 20 }}>⚠️</span>
            <div style={{ fontSize: 13, color: '#ef4444', fontWeight: 600 }}>
              <strong>【管理员提示】</strong> 当前自营商城处于<strong>「已全局关闭停用」</strong>状态，前台普通访客无法看到此板块。您当前处于管理模式，可自由添加商品与配置广告位。
            </div>
          </div>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={handleToggleMallMaster}
            style={{ fontWeight: 700, background: '#10b981', borderColor: '#10b981' }}
          >
            🟢 立即恢复并全网启用
          </button>
        </div>
      )}

      {/* 顶部标题区 */}
      <div
        className="card"
        style={{
          padding: '24px 32px',
          background: 'linear-gradient(135deg, var(--bg2) 0%, var(--bg) 100%)',
          borderRadius: 16,
          border: '1px solid var(--line)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 16 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 6 }}>
              <span style={{ fontSize: 28 }}>🛍️</span>
              <h1 style={{ margin: 0, fontSize: 24, fontWeight: 900, color: 'var(--fg)', letterSpacing: -0.5 }}>
                自营优选 · 商业推广中心
              </h1>
              <span
                style={{
                  fontSize: 11,
                  fontWeight: 800,
                  padding: '3px 8px',
                  borderRadius: 6,
                  background: 'linear-gradient(135deg, #ec4899 0%, #ef4444 100%)',
                  color: '#fff',
                }}
              >
                品质严选
              </span>
              <span
                style={{
                  fontSize: 11,
                  fontWeight: 700,
                  padding: '3px 8px',
                  borderRadius: 6,
                  background: 'rgba(14, 165, 233, 0.15)',
                  color: '#0284c7',
                }}
              >
                全类型发货 · 平台对接
              </span>
            </div>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)', maxWidth: 720 }}>
              站长官方一手货源直供与商业展位 · 支持自动发卡、物流快递、网盘直下与专属人工交付 · 手机扫码或 Telegram 一键直购
            </p>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            {/* Telegram 专属客服与商务入口 */}
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => handleOpenTgModal('平台业务咨询')}
              style={{
                fontWeight: 700,
                fontSize: 12,
                background: 'linear-gradient(135deg, #0ea5e9 0%, #0284c7 100%)',
                color: '#fff',
                border: 'none',
                boxShadow: '0 2px 8px rgba(14, 165, 233, 0.3)',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
              }}
            >
              <span>✈️</span>
              <span>联系站长 ({mallConfig.contact_tg})</span>
            </button>

            <button
              type="button"
              className="btn btn-sm"
              onClick={fetchProducts}
              disabled={loading}
              title="刷新最新商品与状态"
            >
              🔄 刷新
            </button>

            {isAdmin && (
              <>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => handleOpenManage('products')}
                  style={{ fontWeight: 700 }}
                >
                  ➕ 上架自营商品
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => handleOpenManage('config')}
                  style={{ fontWeight: 600 }}
                >
                  ⚙️ 功能与总开关 ({mallConfig.mall_enabled ? '运行中' : '已停用'})
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => handleOpenManage('merchant_16688')}
                  style={{
                    fontWeight: 700,
                    background: 'rgba(52, 109, 219, 0.15)',
                    color: '#2563eb',
                    borderColor: 'rgba(52, 109, 219, 0.3)',
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                  }}
                  title="配置 16688 商家 Open API 网关地址、app_id 与 secret"
                >
                  <span>🔌</span>
                  <span>16688 商家接入</span>
                </button>
              </>
            )}
          </div>
        </div>
      </div>

      {/* 商业广告通栏展示位 */}
      {mallConfig.show_hero_banner && (
        <AdBanner
          slotId="promote_hero_banner"
          onOpenManage={(id) => handleOpenManage('ads', id)}
        />
      )}

      {/* 分类切换与搜索筛选 */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 16,
          background: 'var(--bg2)',
          padding: '12px 20px',
          borderRadius: 14,
          border: '1px solid var(--line)',
        }}
      >
        {/* 分类胶囊 */}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          {CATEGORIES.map((cat) => {
            const isSelected = selectedCategory === cat
            return (
              <button
                key={cat}
                type="button"
                onClick={() => setSelectedCategory(cat)}
                style={{
                  padding: '6px 14px',
                  borderRadius: 20,
                  fontSize: 13,
                  fontWeight: isSelected ? 700 : 500,
                  cursor: 'pointer',
                  border: isSelected ? '1px solid var(--primary)' : '1px solid var(--line)',
                  background: isSelected ? 'var(--primary)' : 'var(--bg)',
                  color: isSelected ? '#ffffff' : 'var(--fg)',
                  transition: 'all 0.15s ease',
                }}
              >
                {cat}
              </button>
            )
          })}
        </div>

        {/* 搜索与结果统计 */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          <div style={{ position: 'relative' }}>
            <input
              type="text"
              className="input input-sm"
              placeholder="搜索商品、发货方式、平台..."
              value={searchKw}
              onChange={(e) => setSearchKw(e.target.value)}
              style={{ paddingLeft: 28, width: 220, borderRadius: 18 }}
            />
            <span style={{ position: 'absolute', left: 9, top: 6, fontSize: 13, color: 'var(--fg2)' }}>🔍</span>
            {searchKw && (
              <button
                type="button"
                onClick={() => setSearchKw('')}
                style={{
                  position: 'absolute',
                  right: 8,
                  top: 5,
                  background: 'none',
                  border: 'none',
                  color: 'var(--fg2)',
                  cursor: 'pointer',
                  fontSize: 12,
                }}
              >
                ✕
              </button>
            )}
          </div>

          <span style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>
            共 <strong style={{ color: 'var(--fg)' }}>{filteredProducts.length}</strong> 件精选商品
          </span>
        </div>
      </div>

      {/* 商品卡片网格瀑布流 */}
      {loading ? (
        <div style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>
          <div style={{ fontSize: 32, marginBottom: 12 }}>⏳</div>
          <p style={{ margin: 0, fontSize: 14 }}>正在加载自营品质商品库...</p>
        </div>
      ) : filteredProducts.length === 0 ? (
        <div
          className="card"
          style={{
            padding: 60,
            textAlign: 'center',
            borderRadius: 16,
            border: '1px dashed var(--line)',
          }}
        >
          <div style={{ fontSize: 40, marginBottom: 12 }}>🛍️</div>
          <h3 style={{ margin: '0 0 6px', fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
            没有找到匹配的自营商品
          </h3>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
            {searchKw ? '尝试换一个关键词搜索，或清除筛选条件' : '暂无上架商品，站长正快马加鞭选品中'}
          </p>
          {isAdmin && (
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => handleOpenManage('products')}
              style={{ marginTop: 16 }}
            >
              ➕ 立即上架新商品
            </button>
          )}
        </div>
      ) : (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))',
            gap: 20,
          }}
        >
          {filteredProducts.map((prod) => {
            const isPinned = Boolean(prod.is_pinned)
            const isEnabled = Boolean(prod.enabled)
            const price = Number(prod.price_yuan || 0)
            const origPrice = Number(prod.original_price || 0)
            const discount = origPrice > price ? (origPrice - price).toFixed(0) : null
            const deliveryBadge =
              DELIVERY_TYPES.find((d) => d.id === prod.delivery_type)?.badge ||
              prod.delivery_type ||
              '🚚 快递包邮'

            return (
              <div
                key={prod.id}
                className="card"
                style={{
                  borderRadius: 16,
                  overflow: 'hidden',
                  display: 'flex',
                  flexDirection: 'column',
                  border: isPinned ? '1px solid rgba(234, 179, 8, 0.4)' : '1px solid var(--line)',
                  boxShadow: isPinned
                    ? '0 6px 20px -2px rgba(234, 179, 8, 0.12)'
                    : '0 4px 16px -2px rgba(0, 0, 0, 0.05)',
                  transition: 'transform 0.2s ease, box-shadow 0.2s ease',
                  background: 'var(--bg)',
                  position: 'relative',
                }}
              >
                {/* 封面图片区 */}
                <div
                  style={{
                    position: 'relative',
                    width: '100%',
                    paddingTop: '75%', // 4:3 比例
                    overflow: 'hidden',
                    background: 'var(--bg2)',
                  }}
                >
                  <img
                    src={prod.cover || 'https://images.unsplash.com/photo-1590658268037-6bf12165a8df?w=600&q=80'}
                    alt={prod.title}
                    style={{
                      position: 'absolute',
                      top: 0,
                      left: 0,
                      width: '100%',
                      height: '100%',
                      objectFit: 'cover',
                      transition: 'transform 0.3s ease',
                    }}
                    onMouseEnter={(e) => (e.currentTarget.style.transform = 'scale(1.05)')}
                    onMouseLeave={(e) => (e.currentTarget.style.transform = 'scale(1)')}
                  />

                  {/* 顶部标签 */}
                  <div
                    style={{
                      position: 'absolute',
                      top: 10,
                      left: 10,
                      display: 'flex',
                      gap: 6,
                      flexWrap: 'wrap',
                    }}
                  >
                    <span
                      style={{
                        padding: '3px 8px',
                        borderRadius: 6,
                        fontSize: 11,
                        fontWeight: 800,
                        background: 'linear-gradient(135deg, #ef4444 0%, #f97316 100%)',
                        color: '#fff',
                        boxShadow: '0 2px 6px rgba(0,0,0,0.2)',
                      }}
                    >
                      {prod.tier_tag || '👑 站长自营'}
                    </span>

                    {/* 发货方式徽章 */}
                    <span
                      style={{
                        padding: '3px 8px',
                        borderRadius: 6,
                        fontSize: 11,
                        fontWeight: 700,
                        background: 'rgba(14, 165, 233, 0.9)',
                        color: '#fff',
                        backdropFilter: 'blur(4px)',
                      }}
                    >
                      {deliveryBadge}
                    </span>

                    {isPinned && (
                      <span
                        style={{
                          padding: '3px 8px',
                          borderRadius: 6,
                          fontSize: 11,
                          fontWeight: 800,
                          background: 'rgba(0, 0, 0, 0.65)',
                          backdropFilter: 'blur(4px)',
                          color: '#facc15',
                          border: '1px solid rgba(250, 204, 21, 0.4)',
                        }}
                      >
                        ⭐ 主推
                      </span>
                    )}
                  </div>

                  {/* 右上角库存/平台 */}
                  <div
                    style={{
                      position: 'absolute',
                      top: 10,
                      right: 10,
                      display: 'flex',
                      gap: 4,
                      flexDirection: 'column',
                      alignItems: 'flex-end',
                    }}
                  >
                    <span
                      style={{
                        padding: '2px 8px',
                        borderRadius: 6,
                        fontSize: 10,
                        fontWeight: 700,
                        background: 'rgba(0, 0, 0, 0.65)',
                        backdropFilter: 'blur(4px)',
                        color: isEnabled ? '#4ade80' : '#cbd5e1',
                      }}
                    >
                      {prod.stock_state || '正常在售'}
                    </span>

                    <span
                      style={{
                        padding: '2px 6px',
                        borderRadius: 4,
                        fontSize: 10,
                        fontWeight: 600,
                        background: 'rgba(168, 85, 247, 0.75)',
                        color: '#fff',
                      }}
                    >
                      {prod.platform || 'Telegram私域'}
                    </span>
                  </div>

                  {/* 销量徽标 */}
                  {prod.sales_text && (
                    <div
                      style={{
                        position: 'absolute',
                        bottom: 8,
                        right: 8,
                        background: 'rgba(0,0,0,0.65)',
                        backdropFilter: 'blur(4px)',
                        color: '#fff',
                        padding: '2px 8px',
                        borderRadius: 6,
                        fontSize: 11,
                        fontWeight: 600,
                      }}
                    >
                      🔥 {prod.sales_text}
                    </div>
                  )}
                </div>

                {/* 卡片正文 */}
                <div style={{ padding: '16px 18px', display: 'flex', flexDirection: 'column', flex: 1 }}>
                  {/* 分类与店铺 */}
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <span style={{ fontSize: 11, color: 'var(--primary)', fontWeight: 700 }}>
                      🏷️ {prod.category || '自选好物'}
                    </span>
                    <span style={{ fontSize: 11, color: 'var(--fg2)', maxWidth: 120, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {prod.shop_name || '自营旗舰店'}
                    </span>
                  </div>

                  {/* 标题 */}
                  <h4
                    style={{
                      margin: '0 0 6px',
                      fontSize: 15,
                      fontWeight: 700,
                      color: 'var(--fg)',
                      lineHeight: 1.4,
                      height: 42,
                      display: '-webkit-box',
                      WebkitLineClamp: 2,
                      WebkitBoxOrient: 'vertical',
                      overflow: 'hidden',
                    }}
                    title={prod.title}
                  >
                    {prod.title}
                  </h4>

                  {/* 亮点卖点 */}
                  <p
                    style={{
                      margin: '0 0 10px',
                      fontSize: 12,
                      color: 'var(--fg2)',
                      lineHeight: 1.4,
                      height: 34,
                      display: '-webkit-box',
                      WebkitLineClamp: 2,
                      WebkitBoxOrient: 'vertical',
                      overflow: 'hidden',
                    }}
                  >
                    {prod.highlight || '源头精工品质保障 · 官方严选直供'}
                  </p>

                  {/* 发货交付提示条 */}
                  {prod.delivery_note && (
                    <div
                      style={{
                        padding: '4px 8px',
                        borderRadius: 6,
                        background: 'rgba(14, 165, 233, 0.08)',
                        border: '1px solid rgba(14, 165, 233, 0.2)',
                        fontSize: 11,
                        color: '#0284c7',
                        marginBottom: 10,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                      title={prod.delivery_note}
                    >
                      📦 交付：{prod.delivery_note}
                    </div>
                  )}

                  {/* 价格栏 */}
                  <div
                    style={{
                      marginTop: 'auto',
                      paddingTop: 10,
                      borderTop: '1px dashed var(--line)',
                      display: 'flex',
                      alignItems: 'baseline',
                      gap: 8,
                      flexWrap: 'wrap',
                    }}
                  >
                    <span style={{ fontSize: 13, color: '#ef4444', fontWeight: 800 }}>¥</span>
                    <span style={{ fontSize: 22, color: '#ef4444', fontWeight: 900, lineHeight: 1 }}>
                      {price.toFixed(2)}
                    </span>

                    {origPrice > price && (
                      <span style={{ fontSize: 12, color: 'var(--fg2)', textDecoration: 'line-through' }}>
                        ¥{origPrice.toFixed(2)}
                      </span>
                    )}

                    {discount && (
                      <span
                        style={{
                          fontSize: 10,
                          padding: '1px 5px',
                          borderRadius: 4,
                          background: 'rgba(239, 68, 68, 0.1)',
                          color: '#ef4444',
                          fontWeight: 700,
                        }}
                      >
                        省¥{discount}
                      </span>
                    )}
                  </div>

                  {/* 操作按钮区 */}
                  <div style={{ display: 'flex', gap: 6, marginTop: 14 }}>
                    {/* 电脑直达购买或对接平台 */}
                    <a
                      href={
                        safeExternalUrl(prod.detail_url) ||
                        safeExternalUrl(
                          `https://t.me/${encodeURIComponent((prod.contact_tg || mallConfig.contact_tg).replace(/^@/, ''))}`,
                        )
                      }
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn btn-sm btn-primary"
                      style={{
                        flex: 1,
                        textAlign: 'center',
                        textDecoration: 'none',
                        fontWeight: 700,
                        fontSize: 12,
                        padding: '6px 0',
                      }}
                    >
                      🛍️ 直达购买 ↗
                    </a>

                    {/* Telegram 直聊与咨询 */}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => handleOpenTgModal(prod.title)}
                      style={{
                        fontWeight: 600,
                        fontSize: 12,
                        padding: '6px 10px',
                        background: 'rgba(14, 165, 233, 0.12)',
                        color: '#0284c7',
                        border: '1px solid rgba(14, 165, 233, 0.25)',
                      }}
                      title="联系站长 Telegram 咨询或下单"
                    >
                      ✈️ TG
                    </button>

                    {/* 手机扫码购买 */}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => handleOpenQrModal(prod)}
                      style={{
                        fontWeight: 600,
                        fontSize: 12,
                        padding: '6px 10px',
                        background: 'var(--bg2)',
                      }}
                      title="手机扫码直达购买"
                    >
                      📱 扫码
                    </button>

                    {/* 参数详情 */}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setDetailItem(prod)}
                      style={{
                        padding: '6px 10px',
                        background: 'var(--bg2)',
                        fontSize: 12,
                      }}
                      title="查看商品详情参数"
                    >
                      📋
                    </button>
                  </div>

                  {/* 管理员专属操作浮条 */}
                  {isAdmin && (
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        marginTop: 10,
                        paddingTop: 8,
                        borderTop: '1px solid var(--line)',
                        fontSize: 11,
                        color: 'var(--fg2)',
                      }}
                    >
                      <span>对接: {prod.platform || 'TG私域'}</span>
                      <button
                        type="button"
                        onClick={() => handleOpenManage('products')}
                        style={{
                          background: 'none',
                          border: 'none',
                          color: 'var(--primary)',
                          cursor: 'pointer',
                          fontWeight: 700,
                          fontSize: 11,
                        }}
                      >
                        ⚙️ 管理配置
                      </button>
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* 📱 手机扫码直购弹窗 */}
      {qrModalItem && (
        <div
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            background: 'rgba(0,0,0,0.65)',
            backdropFilter: 'blur(4px)',
            zIndex: 10000,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 16,
          }}
          onClick={(e) => {
            if (e.target === e.currentTarget) setQrModalItem(null)
          }}
        >
          <div
            className="card"
            style={{
              width: '100%',
              maxWidth: 420,
              borderRadius: 20,
              padding: 24,
              textAlign: 'center',
              background: 'var(--bg)',
              boxShadow: '0 25px 50px -12px rgba(0,0,0,0.3)',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span style={{ fontSize: 20 }}>📱</span>
                <h3 style={{ margin: 0, fontSize: 16, fontWeight: 800, color: 'var(--fg)' }}>
                  手机扫码极速购买
                </h3>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setQrModalItem(null)}
                style={{ padding: '2px 8px' }}
              >
                ✕
              </button>
            </div>

            <p style={{ margin: '0 0 16px', fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
              支持打开<strong>抖音 App</strong>、<strong>微信/手机浏览器</strong> 或 <strong>Telegram</strong> 扫一扫立即直达官方购买页
            </p>

            {/* 二维码容器 */}
            <div
              style={{
                display: 'inline-block',
                background: '#ffffff',
                padding: 16,
                borderRadius: 16,
                boxShadow: '0 4px 16px rgba(0,0,0,0.1)',
                border: '1px solid var(--line)',
                marginBottom: 16,
              }}
            >
              {qrCodeDataUrl ? (
                <img
                  src={qrCodeDataUrl}
                  alt="购买二维码"
                  style={{ width: 190, height: 190, display: 'block' }}
                />
              ) : (
                <div style={{ width: 190, height: 190, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  生成中...
                </div>
              )}
            </div>

            <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)', marginBottom: 4 }}>
              {qrModalItem.title}
            </div>
            <div style={{ fontSize: 16, color: '#ef4444', fontWeight: 800, marginBottom: 8 }}>
              优惠售价: ¥{Number(qrModalItem.price_yuan).toFixed(2)}
            </div>

            {qrModalItem.delivery_note && (
              <div style={{ fontSize: 12, color: '#0284c7', marginBottom: 14 }}>
                📦 发货说明：{qrModalItem.delivery_note}
              </div>
            )}

            <div style={{ display: 'flex', gap: 10 }}>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => handleCopyLink(qrModalItem)}
                style={{ flex: 1, fontWeight: 600 }}
              >
                {copiedId === qrModalItem.id ? '✅ 链接已复制' : '📋 复制购买链接'}
              </button>

              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  const title = qrModalItem.title
                  setQrModalItem(null)
                  handleOpenTgModal(title)
                }}
                style={{
                  flex: 1,
                  fontWeight: 700,
                  background: 'linear-gradient(135deg, #0ea5e9 0%, #0284c7 100%)',
                  color: '#fff',
                  border: 'none',
                }}
              >
                ✈️ 联系 TG 客服
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 📋 商品详情参数与资质透视弹窗 */}
      {detailItem && (
        <div
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            background: 'rgba(0,0,0,0.65)',
            backdropFilter: 'blur(4px)',
            zIndex: 10000,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 16,
          }}
          onClick={(e) => {
            if (e.target === e.currentTarget) setDetailItem(null)
          }}
        >
          <div
            className="card"
            style={{
              width: '100%',
              maxWidth: 640,
              maxHeight: '90vh',
              borderRadius: 20,
              display: 'flex',
              flexDirection: 'column',
              overflow: 'hidden',
              background: 'var(--bg)',
              boxShadow: '0 25px 50px -12px rgba(0,0,0,0.3)',
            }}
          >
            {/* Header */}
            <div
              style={{
                padding: '16px 20px',
                borderBottom: '1px solid var(--line)',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                background: 'var(--bg2)',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ fontSize: 20 }}>📦</span>
                <h3 style={{ margin: 0, fontSize: 16, fontWeight: 800, color: 'var(--fg)' }}>
                  商品全量透视与发货规格说明
                </h3>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setDetailItem(null)}
                style={{ padding: '2px 8px' }}
              >
                ✕
              </button>
            </div>

            {/* Content */}
            <div style={{ flex: 1, overflowY: 'auto', padding: 24 }}>
              <div style={{ display: 'flex', gap: 16, marginBottom: 20, flexWrap: 'wrap' }}>
                <img
                  src={detailItem.cover || 'https://images.unsplash.com/photo-1590658268037-6bf12165a8df?w=600&q=80'}
                  alt={detailItem.title}
                  style={{ width: 140, height: 140, objectFit: 'cover', borderRadius: 12, border: '1px solid var(--line)' }}
                />
                <div style={{ flex: 1, minWidth: 200 }}>
                  <div style={{ display: 'flex', gap: 6, marginBottom: 6, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 11, padding: '2px 8px', borderRadius: 4, background: 'rgba(59, 130, 246, 0.15)', color: 'var(--primary)', fontWeight: 700 }}>
                      {detailItem.tier_tag || '👑 站长自营'}
                    </span>
                    <span style={{ fontSize: 11, padding: '2px 8px', borderRadius: 4, background: 'rgba(14, 165, 233, 0.15)', color: '#0284c7', fontWeight: 700 }}>
                      {DELIVERY_TYPES.find((d) => d.id === detailItem.delivery_type)?.name || detailItem.delivery_type || '🚚 快递物流'}
                    </span>
                    <span style={{ fontSize: 11, padding: '2px 8px', borderRadius: 4, background: 'rgba(34, 197, 94, 0.15)', color: '#16a34a', fontWeight: 600 }}>
                      {detailItem.stock_state || '正常在售'}
                    </span>
                  </div>
                  <h4 style={{ margin: '0 0 6px', fontSize: 16, fontWeight: 800, color: 'var(--fg)' }}>
                    {detailItem.title}
                  </h4>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 8 }}>
                    店铺: <strong>{detailItem.shop_name}</strong> · 对接平台: <strong>{detailItem.platform || 'Telegram私域'}</strong>
                  </div>
                  <div style={{ fontSize: 22, color: '#ef4444', fontWeight: 900 }}>
                    ¥{Number(detailItem.price_yuan).toFixed(2)}
                    {detailItem.original_price ? (
                      <span style={{ fontSize: 13, color: 'var(--fg2)', textDecoration: 'line-through', marginLeft: 8 }}>
                        ¥{Number(detailItem.original_price).toFixed(2)}
                      </span>
                    ) : null}
                  </div>
                </div>
              </div>

              {/* 发货与交付方式详解 */}
              <div style={{ marginBottom: 20 }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                  🚚 发货方式与交付保障
                </div>
                <div style={{ padding: 12, borderRadius: 10, background: 'rgba(14, 165, 233, 0.06)', border: '1px solid rgba(14, 165, 233, 0.2)', fontSize: 13, color: 'var(--fg)', lineHeight: 1.6 }}>
                  <div><strong>当前发货方式：</strong> {DELIVERY_TYPES.find((d) => d.id === detailItem.delivery_type)?.name || detailItem.delivery_type || '🚚 快递物流'}</div>
                  <div style={{ marginTop: 4 }}><strong>交付售后说明：</strong> {detailItem.delivery_note || '下单后极速发货，如有任何问题请随时联系客服'}</div>
                  <div style={{ marginTop: 4 }}><strong>对接联系方式：</strong> Telegram: <strong style={{ color: '#0ea5e9' }}>{detailItem.contact_tg || mallConfig.contact_tg}</strong></div>
                </div>
              </div>

              {/* 核心卖点与亮点 */}
              <div style={{ marginBottom: 20 }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                  💡 核心卖点 & 产品亮点
                </div>
                <div style={{ padding: 12, borderRadius: 10, background: 'var(--bg2)', fontSize: 13, color: 'var(--fg)', lineHeight: 1.6 }}>
                  {detailItem.highlight || '源头严选好物，深度优化供应链，为平台创作者及粉丝提供官方专属特惠及保真售后服务。'}
                </div>
              </div>

              {/* 服务承诺与保障 */}
              <div style={{ marginBottom: 20 }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginBottom: 8 }}>
                  🛡️ 官方自营服务与保障
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 10 }}>
                  <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 12 }}>
                    <div style={{ fontWeight: 700, color: 'var(--fg)' }}>✅ 正品保障</div>
                    <div style={{ color: 'var(--fg2)', fontSize: 11, marginTop: 2 }}>官方源头严选直供</div>
                  </div>
                  <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 12 }}>
                    <div style={{ fontWeight: 700, color: 'var(--fg)' }}>⚡ 极速发货</div>
                    <div style={{ color: 'var(--fg2)', fontSize: 11, marginTop: 2 }}>自动发卡/现货直发</div>
                  </div>
                  <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 12 }}>
                    <div style={{ fontWeight: 700, color: 'var(--fg)' }}>🔄 专属售后</div>
                    <div style={{ color: 'var(--fg2)', fontSize: 11, marginTop: 2 }}>TG: @suimigg 随时协助</div>
                  </div>
                </div>
              </div>
            </div>

            {/* Footer */}
            <div
              style={{
                padding: '14px 24px',
                borderTop: '1px solid var(--line)',
                display: 'flex',
                justifyContent: 'flex-end',
                gap: 12,
                background: 'var(--bg2)',
              }}
            >
              <button
                type="button"
                className="btn"
                onClick={() => {
                  const prod = detailItem
                  setDetailItem(null)
                  handleOpenTgModal(prod.title)
                }}
                style={{
                  background: 'rgba(14, 165, 233, 0.15)',
                  color: '#0284c7',
                  border: '1px solid rgba(14, 165, 233, 0.3)',
                  fontWeight: 700,
                }}
              >
                ✈️ 联系 TG 客服
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  const prod = detailItem
                  setDetailItem(null)
                  handleOpenQrModal(prod)
                }}
              >
                📱 手机扫码购买
              </button>
              <a
                href={
                  safeExternalUrl(detailItem.detail_url) ||
                  safeExternalUrl(
                    `https://t.me/${encodeURIComponent((detailItem.contact_tg || mallConfig.contact_tg).replace(/^@/, ''))}`,
                  )
                }
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-primary"
                style={{ textDecoration: 'none', fontWeight: 700 }}
              >
                🛍️ 直达购买 ↗
              </a>
            </div>
          </div>
        </div>
      )}

      {/* Telegram 专属客服与扫码弹窗 */}
      <TgContactModal
        isOpen={tgModalOpen}
        onClose={() => setTgModalOpen(false)}
        contactTg={mallConfig.contact_tg}
        qrUrl={mallConfig.contact_qr}
        productTitle={tgModalContext}
      />

      {/* 运营与广告管理弹窗 */}
      <AdProductManageModal
        isOpen={manageModalOpen}
        onClose={() => setManageModalOpen(false)}
        initialTab={manageTab}
        initialSlotId={targetSlotId}
        onSuccess={() => {
          fetchConfig()
          fetchProducts()
          window.dispatchEvent(new CustomEvent('ads:refresh'))
        }}
      />
    </div>
  )
}
