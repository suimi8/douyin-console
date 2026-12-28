import { useState, useEffect, useMemo, useCallback, type CSSProperties } from 'react'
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
import { t, useLang } from '../i18n'
import { ACCOUNT_OPS_DICT, PROMOTE_TEXT_KEY, normalizePromoteKey } from '../i18n/accountOps'

/** Display-level mapping for known backend/seed product copy (sales copy goes through salesPrefix); unknown text passes through unchanged. */
function mapPromoteText(raw?: string | null): string | undefined {
  if (!raw) return undefined
  const sold = raw.trim().match(/^\u5df2\u552e\s*(.+?)\s*\u4ef6$/)
  if (sold) return t('acctOps.promote.salesPrefix', { n: sold[1] })
  const key = PROMOTE_TEXT_KEY[normalizePromoteKey(raw)]
  return key ? t(key) : raw
}

const CATEGORIES = [
  { id: 'all', key: 'acctOps.promote.catAll' },
  { id: 'self', key: 'acctOps.promote.catSelf' },
  { id: 'digital', key: 'acctOps.promote.catDigital' },
  { id: 'live', key: 'acctOps.promote.catLive' },
  { id: 'knowledge', key: 'acctOps.promote.catKnowledge' },
  { id: 'creator', key: 'acctOps.promote.catCreator' },
] as const

export default function PromoteCenter() {
  useLang()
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
  const [selectedCategory, setSelectedCategory] = useState<string>('all')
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
      if (selectedCategory !== 'all') {
        if (selectedCategory === 'self') {
          const zhKw = ACCOUNT_OPS_DICT.zh['acctOps.promote.selfKeyword']
          if (!p.tier_tag?.includes(zhKw) && !p.tier_tag?.toLowerCase().includes('self')) return false
        } else {
          const catObj = CATEGORIES.find((c) => c.id === selectedCategory)
          const zhLabel = catObj ? ACCOUNT_OPS_DICT.zh[catObj.key] : ''
          const enLabel = catObj ? ACCOUNT_OPS_DICT.en[catObj.key] : ''
          if (p.category !== selectedCategory && p.category !== zhLabel && p.category !== enLabel) return false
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
          {t('acctOps.promote.maintTitle')}
        </h2>
        <p style={{ margin: '0 0 24px', fontSize: 14, color: 'var(--fg2)', lineHeight: 1.6 }}>
          {t('acctOps.promote.maintDesc')}
        </p>

        <div style={{ display: 'flex', justifyContent: 'center', gap: 12 }}>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => handleOpenTgModal(t('acctOps.promote.bizConsult'))}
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
            {t('acctOps.promote.contactOwnerTg', { tg: mallConfig.contact_tg })}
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14, paddingBottom: 32 }}>
      {/* 管理员停用警告条（单行左右对齐） */}
      {!mallConfig.mall_enabled && isAdmin && (
        <div
          style={{
            padding: '8px 16px',
            borderRadius: 10,
            background: 'rgba(239, 68, 68, 0.1)',
            border: '1px solid rgba(239, 68, 68, 0.3)',
            display: 'flex',
            flexDirection: 'row',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 10,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flex: '1 1 300px' }}>
            <span style={{ fontSize: 16, flexShrink: 0 }}>⚠️</span>
            <div style={{ fontSize: 12.5, color: '#ef4444', fontWeight: 600, lineHeight: 1.4 }}>
              <strong>{t('acctOps.promote.adminBannerLabel')}</strong> {t('acctOps.promote.adminBannerMid')}<strong>{t('acctOps.promote.adminBannerClosed')}</strong>{t('acctOps.promote.adminBannerTail')}
            </div>
          </div>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={handleToggleMallMaster}
            style={{ fontWeight: 700, background: '#10b981', borderColor: '#10b981', flexShrink: 0 }}
          >
            {t('acctOps.promote.enableNow')}
          </button>
        </div>
      )}

      {/* 顶部标题区（紧凑 Hero） */}
      <div
        className="card"
        style={{
          padding: '14px 20px',
          background: 'linear-gradient(135deg, var(--bg2) 0%, var(--bg) 100%)',
          borderRadius: 12,
          border: '1px solid var(--line)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
          <div style={{ minWidth: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 20 }}>🛍️</span>
              <h1 style={{ margin: 0, fontSize: 18, fontWeight: 900, color: 'var(--fg)', letterSpacing: -0.3 }}>
                {t('acctOps.promote.heroTitle')}
              </h1>
              <span
                style={{
                  fontSize: 11,
                  fontWeight: 800,
                  padding: '2px 7px',
                  borderRadius: 6,
                  background: 'linear-gradient(135deg, #ec4899 0%, #ef4444 100%)',
                  color: '#fff',
                }}
              >
                {t('acctOps.promote.badgeQuality')}
              </span>
              <span
                style={{
                  fontSize: 11,
                  fontWeight: 700,
                  padding: '2px 7px',
                  borderRadius: 6,
                  background: 'rgba(14, 165, 233, 0.15)',
                  color: '#0284c7',
                }}
              >
                {t('acctOps.promote.badgeDelivery')}
              </span>
            </div>
            <p style={{ margin: 0, fontSize: 12, color: 'var(--fg2)', maxWidth: 680 }}>
              {t('acctOps.promote.heroDesc')}
            </p>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            {/* Telegram 专属客服与商务入口 */}
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => handleOpenTgModal(t('acctOps.promote.bizConsult'))}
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
              <span>{t('acctOps.promote.contactShort', { tg: mallConfig.contact_tg })}</span>
            </button>

            <button
              type="button"
              className="btn btn-sm"
              onClick={fetchProducts}
              disabled={loading}
              title={t('acctOps.promote.refreshTitle')}
            >
              {t('acctOps.promote.refreshBtn')}
            </button>

            {isAdmin && (
              <>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => handleOpenManage('products')}
                  style={{ fontWeight: 700 }}
                >
                  {t('acctOps.promote.addProductBtn')}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => handleOpenManage('config')}
                  style={{ fontWeight: 600 }}
                >
                  {t('acctOps.promote.masterSwitchBtn', { status: mallConfig.mall_enabled ? t('acctOps.promote.statusRunning') : t('acctOps.promote.statusStopped') })}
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
                  title={t('acctOps.promote.merchant16688Title')}
                >
                  <span>🔌</span>
                  <span>{t('acctOps.promote.merchant16688Btn')}</span>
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
          gap: 12,
          background: 'var(--bg2)',
          padding: '9px 14px',
          borderRadius: 12,
          border: '1px solid var(--line)',
        }}
      >
        {/* 分类胶囊 */}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          {CATEGORIES.map((cat) => {
            const isSelected = selectedCategory === cat.id
            return (
              <button
                key={cat.id}
                type="button"
                onClick={() => setSelectedCategory(cat.id)}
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
                {t(cat.key)}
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
              placeholder={t('acctOps.promote.searchPh')}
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
            {t('acctOps.promote.countSummary', { n: filteredProducts.length })}
          </span>
        </div>
      </div>

      {/* 商品卡片网格瀑布流 */}
      {loading ? (
        <div style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>
          <div style={{ fontSize: 32, marginBottom: 12 }}>⏳</div>
          <p style={{ margin: 0, fontSize: 14 }}>{t('acctOps.promote.loading')}</p>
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
            {t('acctOps.promote.emptyTitle')}
          </h3>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
            {searchKw ? t('acctOps.promote.emptySearchHint') : t('acctOps.promote.emptyCatalogHint')}
          </p>
          {isAdmin && (
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => handleOpenManage('products')}
              style={{ marginTop: 16 }}
            >
              {t('acctOps.promote.addFirstBtn')}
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
              t('acctOps.promote.defaultDeliveryBadge')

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

                  {/* 封面角标：最多保留 2 个核心角标（左上角 1 个 + 右下角 1 个，绝不碰撞） */}
                  <div
                    style={{
                      position: 'absolute',
                      top: 10,
                      left: 10,
                      maxWidth: 'calc(100% - 20px)',
                    }}
                  >
                    <span
                      style={{
                        display: 'inline-block',
                        padding: '3px 8px',
                        borderRadius: 6,
                        fontSize: 11,
                        fontWeight: 800,
                        background: isPinned
                          ? 'linear-gradient(135deg, #f59e0b 0%, #ef4444 100%)'
                          : 'linear-gradient(135deg, #ef4444 0%, #f97316 100%)',
                        color: '#fff',
                        boxShadow: '0 2px 6px rgba(0,0,0,0.2)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        maxWidth: '100%',
                      }}
                    >
                      {isPinned ? t('acctOps.promote.pinnedTag', { tag: mapPromoteText(prod.tier_tag) || t('acctOps.promote.defaultSelfShort') }) : (mapPromoteText(prod.tier_tag) || t('acctOps.promote.defaultSelfTag'))}
                    </span>
                  </div>

                  {/* 销量徽标（第 2 个封面角标，右下角） */}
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
                      🔥 {mapPromoteText(prod.sales_text)}
                    </div>
                  )}
                </div>

                {/* 卡片正文 */}
                <div style={{ padding: '14px 16px', display: 'flex', flexDirection: 'column', flex: 1 }}>
                  {/* 封面下移的状态/发货/平台标签条（与封面角标彻底分离防重叠） */}
                  <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 5, marginBottom: 8 }}>
                    <span
                      style={{
                        padding: '2px 7px',
                        borderRadius: 5,
                        fontSize: 10.5,
                        fontWeight: 700,
                        background: 'rgba(14, 165, 233, 0.12)',
                        color: '#0284c7',
                      }}
                    >
                      {deliveryBadge}
                    </span>
                    <span
                      style={{
                        padding: '2px 7px',
                        borderRadius: 5,
                        fontSize: 10.5,
                        fontWeight: 700,
                        background: isEnabled ? 'rgba(16, 185, 129, 0.12)' : 'var(--bg2)',
                        color: isEnabled ? '#059669' : 'var(--fg2)',
                      }}
                    >
                      {mapPromoteText(prod.stock_state) || t('acctOps.promote.defaultStock')}
                    </span>
                    <span
                      style={{
                        padding: '2px 7px',
                        borderRadius: 5,
                        fontSize: 10.5,
                        fontWeight: 600,
                        background: 'rgba(168, 85, 247, 0.12)',
                        color: '#9333ea',
                      }}
                    >
                      {prod.platform || t('acctOps.promote.defaultPlatform')}
                    </span>
                  </div>
                  {/* 分类与店铺 */}
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <span style={{ fontSize: 11, color: 'var(--primary)', fontWeight: 700 }}>
                      🏷️ {mapPromoteText(prod.category) || t('acctOps.promote.defaultCategory')}
                    </span>
                    <span style={{ fontSize: 11, color: 'var(--fg2)', maxWidth: 120, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {mapPromoteText(prod.shop_name) || t('acctOps.promote.defaultShop')}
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
                    {mapPromoteText(prod.title)}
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
                    {mapPromoteText(prod.highlight) || t('acctOps.promote.defaultHighlight')}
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
                      {t('acctOps.promote.deliveryPrefix', { note: mapPromoteText(prod.delivery_note) || prod.delivery_note })}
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
                        {t('acctOps.promote.saveYuan', { n: discount })}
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
                      {t('acctOps.promote.buyDirect')}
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
                      title={t('acctOps.promote.contactTgTitle')}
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
                      title={t('acctOps.promote.scanBuyTitle')}
                    >
                      {t('acctOps.promote.scanBtn')}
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
                      title={t('acctOps.promote.detailTitleAttr')}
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
                      <span>{t('acctOps.promote.channelPrefix', { p: prod.platform || t('acctOps.promote.defaultPlatformShort') })}</span>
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
                        {t('acctOps.promote.manageConfigBtn')}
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
            zIndex: 'var(--z-modal, 1300)' as CSSProperties['zIndex'],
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
                  {t('acctOps.promote.qrModalTitle')}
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
              {t('acctOps.promote.qrModalHint')}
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
                  alt={t('acctOps.promote.qrAlt')}
                  style={{ width: 190, height: 190, display: 'block' }}
                />
              ) : (
                <div style={{ width: 190, height: 190, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  {t('acctOps.promote.generating')}
                </div>
              )}
            </div>

            <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)', marginBottom: 4 }}>
              {mapPromoteText(qrModalItem.title)}
            </div>
            <div style={{ fontSize: 16, color: '#ef4444', fontWeight: 800, marginBottom: 8 }}>
              {t('acctOps.promote.promoPrice', { price: Number(qrModalItem.price_yuan).toFixed(2) })}
            </div>

            {qrModalItem.delivery_note && (
              <div style={{ fontSize: 12, color: '#0284c7', marginBottom: 14 }}>
                {t('acctOps.promote.shipNotePrefix', { note: mapPromoteText(qrModalItem.delivery_note) || qrModalItem.delivery_note })}
              </div>
            )}

            <div style={{ display: 'flex', gap: 10 }}>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => handleCopyLink(qrModalItem)}
                style={{ flex: 1, fontWeight: 600 }}
              >
                {copiedId === qrModalItem.id ? t('acctOps.promote.linkCopied') : t('acctOps.promote.copyBuyLink')}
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
                {t('acctOps.promote.contactTgBtn')}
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
            zIndex: 'var(--z-modal, 1300)' as CSSProperties['zIndex'],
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
                  {t('acctOps.promote.detailModalTitle')}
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
                      {mapPromoteText(detailItem.tier_tag) || t('acctOps.promote.defaultSelfTag')}
                    </span>
                    <span style={{ fontSize: 11, padding: '2px 8px', borderRadius: 4, background: 'rgba(14, 165, 233, 0.15)', color: '#0284c7', fontWeight: 700 }}>
                      {DELIVERY_TYPES.find((d) => d.id === detailItem.delivery_type)?.name || detailItem.delivery_type || t('acctOps.promote.defaultDeliveryName')}
                    </span>
                    <span style={{ fontSize: 11, padding: '2px 8px', borderRadius: 4, background: 'rgba(34, 197, 94, 0.15)', color: '#16a34a', fontWeight: 600 }}>
                      {mapPromoteText(detailItem.stock_state) || t('acctOps.promote.defaultStock')}
                    </span>
                  </div>
                  <h4 style={{ margin: '0 0 6px', fontSize: 16, fontWeight: 800, color: 'var(--fg)' }}>
                    {mapPromoteText(detailItem.title)}
                  </h4>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 8 }}>
                    {t('acctOps.promote.shopAndPlatform', { shop: mapPromoteText(detailItem.shop_name) || detailItem.shop_name || '', platform: detailItem.platform || t('acctOps.promote.defaultPlatform') })}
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
                  {t('acctOps.promote.shipSection')}
                </div>
                <div style={{ padding: 12, borderRadius: 10, background: 'rgba(14, 165, 233, 0.06)', border: '1px solid rgba(14, 165, 233, 0.2)', fontSize: 13, color: 'var(--fg)', lineHeight: 1.6 }}>
                  <div><strong>{t('acctOps.promote.currDelivery')}</strong> {DELIVERY_TYPES.find((d) => d.id === detailItem.delivery_type)?.name || detailItem.delivery_type || t('acctOps.promote.defaultDeliveryName')}</div>
                  <div style={{ marginTop: 4 }}><strong>{t('acctOps.promote.afterSalesLabel')}</strong> {mapPromoteText(detailItem.delivery_note) || t('acctOps.promote.defaultAfterSales')}</div>
                  <div style={{ marginTop: 4 }}><strong>{t('acctOps.promote.contactLabel')}</strong> Telegram: <strong style={{ color: '#0ea5e9' }}>{detailItem.contact_tg || mallConfig.contact_tg}</strong></div>
                </div>
              </div>

              {/* 核心卖点与亮点 */}
              <div style={{ marginBottom: 20 }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                  {t('acctOps.promote.highlightSection')}
                </div>
                <div style={{ padding: 12, borderRadius: 10, background: 'var(--bg2)', fontSize: 13, color: 'var(--fg)', lineHeight: 1.6 }}>
                  {mapPromoteText(detailItem.highlight) || t('acctOps.promote.defaultDetailHighlight')}
                </div>
              </div>

              {/* 服务承诺与保障 */}
              <div style={{ marginBottom: 20 }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginBottom: 8 }}>
                  {t('acctOps.promote.guaranteeSection')}
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 10 }}>
                  <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 12 }}>
                    <div style={{ fontWeight: 700, color: 'var(--fg)' }}>{t('acctOps.promote.guarAuthTitle')}</div>
                    <div style={{ color: 'var(--fg2)', fontSize: 11, marginTop: 2 }}>{t('acctOps.promote.guarAuthDesc')}</div>
                  </div>
                  <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 12 }}>
                    <div style={{ fontWeight: 700, color: 'var(--fg)' }}>{t('acctOps.promote.guarFastTitle')}</div>
                    <div style={{ color: 'var(--fg2)', fontSize: 11, marginTop: 2 }}>{t('acctOps.promote.guarFastDesc')}</div>
                  </div>
                  <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 12 }}>
                    <div style={{ fontWeight: 700, color: 'var(--fg)' }}>{t('acctOps.promote.guarSupportTitle')}</div>
                    <div style={{ color: 'var(--fg2)', fontSize: 11, marginTop: 2 }}>{t('acctOps.promote.guarSupportDesc')}</div>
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
                {t('acctOps.promote.contactTgBtn')}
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
                {t('acctOps.promote.qrBuyBtn')}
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
                {t('acctOps.promote.buyDirect')}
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
