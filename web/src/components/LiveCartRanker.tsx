import { t, useLang } from '../i18n'
import QRCode from 'qrcode'
import { useState, useEffect, useMemo, useCallback } from 'react'
import { api, getConsoleToken } from '../api'
import { useViewMode } from '../hooks/useViewMode'
import { HelpTipPopover } from './HelpTip'
import { useAccount } from '../AccountContext'
import AdBanner from './AdBanner'
import { toast } from './Toast'
import { safeExternalUrl } from '../lib/safeUrl'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from './StepWizard'

type CartStep = 'pick' | 'rank' | 'export'

export interface CartProduct {
  rank: number
  cart_index: number
  product_id: string
  promotion_id: string
  title: string
  category?: string
  price_fen: number
  price_yuan: number
  price_str: string
  sales_num: number
  sales_str: string
  estimated_gmv: number
  gmv_str: string
  tier_tag: string
  tier_color: string
  tier_level: string
  stock_state: string
  in_stock: boolean
  shop_name: string
  detail_url: string
  cover?: string
}

export interface ProductDetailResp {
  ok: boolean
  is_sample?: boolean
  channel?: string
  channel_name?: string
  room_id?: string
  product_id?: string
  promotion_id?: string
  category?: string
  attributes?: Array<{ name: string; value: string }>
  attribute_count?: number
  image_count?: number
  images?: string[]
  missing_note?: string
  upstream_error?: string
}

export interface CartAnalyticsResp {
  ok: boolean
  room_id: string
  author_id?: string
  anchor_name?: string
  total_products: number
  total_sales: number
  total_sales_str: string
  total_gmv: number
  total_gmv_str: string
  avg_price: number
  avg_price_str: string
  bestsellers_count: number
  top_10?: CartProduct[]
  products: CartProduct[]
  shop_info?: { name?: string; score?: string }
  note?: string
  error?: string
}

export interface FollowedStreamer {
  room_id: string
  title?: string
  user_count?: number
  cover?: string
  owner?: {
    uid?: string
    nickname?: string
    sec_uid?: string
  }
  cart?: {
    show_cart?: boolean
    has_commerce_goods?: boolean
  }
}

export interface MonitoredRoom {
  room_id: string
  title?: string
  anchor_name?: string
  ts: number
}

const MONITORED_STORAGE_KEY = 'live_cart.monitored_rooms'

function readMonitoredRooms(): MonitoredRoom[] {
  try {
    const raw = localStorage.getItem(MONITORED_STORAGE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed : []
  } catch {
    return []
  }
}

function saveMonitoredRoom(item: MonitoredRoom): MonitoredRoom[] {
  try {
    const prev = readMonitoredRooms()
    const next = [item, ...prev.filter((r) => r.room_id !== item.room_id)].slice(0, 30)
    localStorage.setItem(MONITORED_STORAGE_KEY, JSON.stringify(next))
    return next
  } catch {
    return []
  }
}

function removeMonitoredRoom(roomId: string): MonitoredRoom[] {
  try {
    const prev = readMonitoredRooms()
    const next = prev.filter((r) => r.room_id !== roomId)
    localStorage.setItem(MONITORED_STORAGE_KEY, JSON.stringify(next))
    return next
  } catch {
    return []
  }
}

export default function LiveCartRanker(props: { initialRoomId?: string }) {
  const [lang] = useLang()
  const { showDetails } = useViewMode()
  const { activeAccountId } = useAccount()

  const [step, setStep] = useState<CartStep>('pick')
  const [roomId, setRoomId] = useState(props.initialRoomId || '')
  const [loading, setLoading] = useState(false)
  const [data, setData] = useState<CartAnalyticsResp | null>(null)
  const [error, setError] = useState<string | null>(null)

  // Followed streamers feed & Monitored rooms
  const [followedRooms, setFollowedRooms] = useState<FollowedStreamer[]>([])
  const [loadingFollowed, setLoadingFollowed] = useState(false)
  const [savedRooms, setSavedRooms] = useState<MonitoredRoom[]>(() => readMonitoredRooms())

  // Filters & Sorting
  const [sortBy, setSortBy] = useState<'sales_desc' | 'gmv_desc' | 'price_desc' | 'price_asc' | 'cart_index'>('sales_desc')
  const [tierFilter, setTierFilter] = useState<string>('all')
  const [searchKeyword, setSearchKeyword] = useState<string>('')
  const [pageSize, setPageSize] = useState<number>(50)
  const [currentPage, setCurrentPage] = useState<number>(1)
  const [exporting, setExporting] = useState<boolean>(false)

  // Copy feedback
  const [copiedId, setCopiedId] = useState<string | null>(null)
  const [selectedProduct, setSelectedProduct] = useState<CartProduct | null>(null)
  const [qrCodeUrl, setQrCodeUrl] = useState<string>('')
  const [detailData, setDetailData] = useState<ProductDetailResp | null>(null)
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false)
  const [modalTab, setModalTab] = useState<'overview' | 'attrs' | 'gallery'>('overview')
  const [previewImage, setPreviewImage] = useState<string | null>(null)

  // Fetch followed live streamers
  const loadFollowFeed = useCallback(async () => {
    setLoadingFollowed(true)
    try {
      const res = await api.get<{ rooms_slim?: FollowedStreamer[] }>('/api/live/follow_feed', {
        account_id: activeAccountId || undefined,
      })
      setFollowedRooms(res?.rooms_slim || [])
    } catch (err) {
      console.warn(t('liveStd.k1602'), err)
    } finally {
      setLoadingFollowed(false)
    }
  }, [activeAccountId])

  useEffect(() => {
    loadFollowFeed()
  }, [loadFollowFeed])

    // Resolve raw input (URL / web_rid) to 19-digit room_id
  const resolveTargetRoomId = async (input: string): Promise<string> => {
    const raw = (input || '').trim()
    if (!raw) return ''
    if (/^\d{15,}$/.test(raw)) return raw
    const qMatch = raw.match(/[?&]room_id=(\d{15,})/)
    if (qMatch) return qMatch[1]

    try {
      const res = await api.post<{ ok?: boolean; room_id?: string }>('/api/live/resolve_room', {
        url: raw,
        account_id: activeAccountId || undefined,
      }, undefined, 45000)
      if (res && res.ok && res.room_id) {
        return String(res.room_id)
      }
      // 解析器明确失败: 把原因透传给用户, 不要把整条 URL 当 room_id 再发一次,
      // 否则后端会收到一个非法的 room_id, 报出误导性的错误。
      throw new Error((res as any)?.error || t('liveStd.k1601'))
    } catch (e) {
      const msg = (e as any)?.message || t('liveStd.k1600')
      console.warn(t('liveStd.k1599'), e)
      throw new Error(msg)
    }
  }

  // Fetch Cart Analytics (100% Real Douyin Data)
  const fetchAnalytics = useCallback(async (targetRoom: string) => {
    const cleanRid = targetRoom.trim()
    if (!cleanRid) {
      setError(t('liveStd.k1594'))
      return
    }
    setLoading(true)
    setError(null)
    try {
      const res = await api.get<CartAnalyticsResp>('/api/live/cart/analytics', {
        room_id: cleanRid,
        max_products: 300,
        account_id: activeAccountId || undefined,
      })
      if (res && res.ok) {
        setData(res)
        setCurrentPage(1)

        // Auto save to user's monitored rooms list
        const anchor = res.anchor_name || res.shop_info?.name || t('liveStd.k1543')
        const title = res.products?.[0]?.title
          ? t('liveStd.k1598', { v0: res.total_products, v1: res.products[0].title.slice(0, 14) })
          : t('liveStd.k1597', { v0: cleanRid })
        const item: MonitoredRoom = {
          room_id: cleanRid,
          title,
          anchor_name: anchor,
          ts: Date.now(),
        }
        setSavedRooms(saveMonitoredRoom(item))
        if ((res.products?.length ?? 0) > 0) {
          setStep('rank')
        }
      } else {
        setData(null)
        setError(res?.note || (res as any)?.error || t('liveStd.k1596'))
      }
    } catch (err: any) {
      setData(null)
      setError(err?.message || t('liveStd.k1595'))
    } finally {
      setLoading(false)
    }
  }, [activeAccountId])

  // Handle manual start click
  const handleStartScrape = async (targetInput?: string) => {
    const raw = (targetInput ?? roomId).trim()
    if (!raw) {
      setError(t('liveStd.k1594'))
      return
    }
    setLoading(true)
    setError(null)
    try {
      const resolvedRid = await resolveTargetRoomId(raw)
      if (resolvedRid && resolvedRid !== raw) {
        setRoomId(resolvedRid)
      }
      await fetchAnalytics(resolvedRid || raw)
    } catch (err: any) {
      setError(err?.message || t('liveStd.k1593'))
      setLoading(false)
    }
  }

  // Auto fetch initial data if initialRoomId is provided from route/props
  useEffect(() => {
    if (props.initialRoomId && !props.initialRoomId.startsWith('sample')) {
      setRoomId(props.initialRoomId)
      void fetchAnalytics(props.initialRoomId)
    }
  }, [props.initialRoomId, fetchAnalytics])

  // Product detail loading
  useEffect(() => {
    if (selectedProduct && selectedProduct.detail_url) {
      QRCode.toDataURL(selectedProduct.detail_url, { width: 180, margin: 1 })
        .then((url) => setQrCodeUrl(url))
        .catch(() => setQrCodeUrl(''))
    } else {
      setQrCodeUrl('')
    }

    if (selectedProduct) {
      setModalTab('overview')
      setPreviewImage(null)
      setLoadingDetail(true)
      api.get<ProductDetailResp>('/api/live/product', {
        room_id: roomId.trim(),
        product_id: selectedProduct.product_id,
        promotion_id: selectedProduct.promotion_id,
        account_id: activeAccountId || undefined,
      })
        .then((res) => {
          if (res && res.ok) {
            setDetailData(res)
          } else {
            setDetailData(null)
          }
        })
        .catch(() => setDetailData(null))
        .finally(() => setLoadingDetail(false))
    } else {
      setDetailData(null)
      setLoadingDetail(false)
    }
  }, [selectedProduct, roomId, activeAccountId])

  const getCategoryEmoji = (category?: string) => {
    const c = category || ''
    if (c.includes('\u670d\u9970') || c.includes('\u5973\u88c5')) return '👗'
    if (c.includes('\u7f8e\u5986') || c.includes('\u4e2a\u62a4')) return '💄'
    if (c.includes('\u98df\u54c1') || c.includes('\u751f\u9c9c')) return '🍎'
    if (c.includes('\u6570\u7801') || c.includes('\u5bb6\u7535')) return '🎧'
    if (c.includes('\u5bb6\u5c45') || c.includes('\u65e5\u7528')) return '🧴'
    return '🛍️'
  }

  // Filtered & Sorted products
  const displayProducts = useMemo(() => {
    if (!data || !Array.isArray(data.products)) return []
    let list = [...data.products]

    // 1. Keyword search
    if (searchKeyword.trim()) {
      const kw = searchKeyword.trim().toLowerCase()
      list = list.filter((p) =>
        p.title.toLowerCase().includes(kw) ||
        p.product_id.includes(kw) ||
        p.shop_name.toLowerCase().includes(kw) ||
        (p.category && p.category.toLowerCase().includes(kw))
      )
    }

    // 2. Tier filter
    if (tierFilter !== 'all') {
      list = list.filter((p) => p.tier_level === tierFilter)
    }

    // 3. Sorting
    list.sort((a, b) => {
      if (sortBy === 'sales_desc') return b.sales_num - a.sales_num || b.estimated_gmv - a.estimated_gmv
      if (sortBy === 'gmv_desc') return b.estimated_gmv - a.estimated_gmv || b.sales_num - a.sales_num
      if (sortBy === 'price_desc') return b.price_yuan - a.price_yuan
      if (sortBy === 'price_asc') return a.price_yuan - b.price_yuan
      if (sortBy === 'cart_index') return a.cart_index - b.cart_index
      return 0
    })

    return list
  }, [data, searchKeyword, tierFilter, sortBy])

  // Pagination
  const totalItems = displayProducts.length
  const totalPages = pageSize === 0 ? 1 : Math.ceil(totalItems / pageSize)
  const paginatedList = useMemo(() => {
    if (pageSize === 0) return displayProducts
    const start = (currentPage - 1) * pageSize
    return displayProducts.slice(start, start + pageSize)
  }, [displayProducts, currentPage, pageSize])

  const getPcMallUrl = (title: string) => `https://www.douyin.com/root/search/mall?keyword=${encodeURIComponent(title)}`

  const handleCopy = (text: string, id: string) => {
    navigator.clipboard.writeText(text)
    setCopiedId(id)
    setTimeout(() => setCopiedId(null), 1800)
  }

  const handleExportCsv = async () => {
    const target = roomId.trim()
    if (!target) {
      toast.warn(t('liveStd.k1592'))
      return
    }
    try {
      setExporting(true)
      const token = getConsoleToken()
      const headers: Record<string, string> = {}
      if (token) {
        headers['Authorization'] = `Bearer ${token}`
        headers['X-Console-Token'] = token
      }
      const res = await fetch(`/api/live/cart/export?room_id=${encodeURIComponent(target)}&max_products=300`, {
        headers,
      })
      if (!res.ok) {
        let msg = await res.text()
        try {
          const j = JSON.parse(msg)
          if (j.detail) msg = j.detail
        } catch {}
        toast.error(t('liveStd.k1591', { v0: msg }))
        return
      }
      const blob = await res.blob()
      const cd = res.headers.get('Content-Disposition') || ''
      const m = /filename="?([^";]+)"?/.exec(cd)
      const fname = m ? m[1] : `live_cart_rank_${target}.csv`
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = fname
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } catch (e: any) {
      toast.error(t('liveStd.k1590', { v0: e.message || String(e) }))
    } finally {
      setExporting(false)
    }
  }

  const hasFetchedProducts = Boolean(data?.ok && (data.products?.length ?? 0) > 0)

  const tierCounts = useMemo(() => {
    const counts = { S: 0, A: 0, B: 0, C: 0 }
    for (const p of data?.products ?? []) {
      if (p.tier_level === 'S') counts.S += 1
      else if (p.tier_level === 'A') counts.A += 1
      else if (p.tier_level === 'B') counts.B += 1
      else counts.C += 1
    }
    return counts
  }, [data])

  const topHighlightProducts = useMemo(() => {
    const all = data?.products ?? []
    const sTier = all.filter((p) => p.tier_level === 'S')
    const base = sTier.length > 0 ? sTier : all
    return [...base]
      .sort((a, b) => b.sales_num - a.sales_num || b.estimated_gmv - a.estimated_gmv)
      .slice(0, 6)
  }, [data])

  const wizardSteps = useMemo<WizardStepDef<CartStep>[]>(
    () =>
      showDetails
        ? [
            {
              id: 'pick',
              title: t('liveStd.k1556'),
              desc: t('liveStd.k1589'),
              done: hasFetchedProducts,
              badge: data?.products?.length ? t('liveStd.k1588', { v0: data.products.length }) : t('liveStd.k1587'),
            },
            {
              id: 'rank',
              title: t('liveStd.k1516'),
              desc: t('liveStd.k1586'),
              done: displayProducts.length > 0,
              badge: data?.bestsellers_count ? t('liveStd.k1585', { v0: data.bestsellers_count }) : t('liveStd.k1575', { v0: displayProducts.length }),
              lockReason: t('liveStd.k1584'),
            },
            {
              id: 'export',
              title: t('liveStd.k1422'),
              desc: t('liveStd.k1583'),
              unlocked: hasFetchedProducts,
              done: hasFetchedProducts,
              badge: t('liveStd.k1571'),
              lockReason: t('liveStd.k1582'),
            },
          ]
        : [
            {
              id: 'pick',
              title: t('liveStd.k1581'),
              desc: t('liveStd.k1580'),
              done: hasFetchedProducts,
              badge: data?.products?.length ? t('liveStd.k1579', { v0: data.products.length }) : t('liveStd.k0236'),
            },
            {
              id: 'rank',
              title: t('liveStd.k1578'),
              desc: t('liveStd.k1577'),
              done: displayProducts.length > 0,
              badge: data?.bestsellers_count ? t('liveStd.k1576', { v0: data.bestsellers_count }) : t('liveStd.k1575', { v0: displayProducts.length }),
              lockReason: t('liveStd.k1574'),
            },
            {
              id: 'export',
              title: t('liveStd.k1573'),
              desc: t('liveStd.k1572'),
              unlocked: hasFetchedProducts,
              done: hasFetchedProducts,
              badge: t('liveStd.k1571'),
              lockReason: t('liveStd.k1570'),
            },
          ],
    [showDetails, hasFetchedProducts, data?.products?.length, data?.bestsellers_count, displayProducts.length, lang],
  )

  return (
    <div className="wiz-shell">
      {/* 紧凑顶部标题卡片 */}
      <div className="card" style={{ padding: '16px 20px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <h2 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: 'var(--fg)' }}>
                {showDetails ? t('liveStd.k1569') : t('liveStd.k1568')}
              </h2>
              <HelpTipPopover
                size="sm"
                title={t('liveStd.k1567')}
                items={[
                  t('liveStd.k1566'),
                  t('liveStd.k1565'),
                  t('liveStd.k1564'),
                ]}
              />
              {showDetails && (
                <span style={{
                  padding: '2px 8px',
                  borderRadius: 6,
                  fontSize: 12,
                  fontWeight: 700,
                  background: 'rgba(59, 130, 246, 0.15)',
                  color: '#2563eb',
                }}>
                  {t('liveStd.k1563')}
                </span>
              )}
              {data && (
                <span style={{
                  padding: '2px 10px',
                  borderRadius: 6,
                  fontSize: 12,
                  fontWeight: 600,
                  background: 'rgba(16, 185, 129, 0.15)',
                  color: '#059669',
                  border: '1px solid rgba(16, 185, 129, 0.3)',
                }}>
                  {showDetails
                    ? t('liveStd.k1562', { v0: data.room_id })
                    : t('liveStd.k1560', { v0: data.anchor_name || data.shop_info?.name || t('liveStd.k1561'), v1: data.total_products })}
                </span>
              )}
            </div>
          </div>

          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <button
              type="button"
              onClick={() => { window.location.hash = '#/promote' }}
              className="btn btn-sm"
              style={{
                fontSize: 12,
                padding: '7px 14px',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
                fontWeight: 600,
                border: '1px solid var(--line)',
                background: 'var(--bg2)',
              }}
            >
              {t('liveStd.k1559')}
            </button>
          </div>
        </div>
      </div>

      {/* 3 步顺序向导导航条 */}
      <StepWizardBar
        title={showDetails ? t('liveStd.k1558') : t('liveStd.k1557')}
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
      />

      {/* ======================================================== 第 1 步：选取带货直播间抓取商品 ======================================================== */}
      {step === 'pick' && (
        <div className="wiz-panel-stage">
          {showDetails && (
            <StepStageBanner
              stepNumber={1}
              title={t('liveStd.k1556')}
              subtitle={t('liveStd.k1555')}
            />
          )}

          {/* 途径 1：手动添加/输入直播间 + 监控历史 */}
          <div className="card" style={{ padding: 20 }}>
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
              <div style={{ display: 'flex', gap: 8, flex: 1, minWidth: 280 }}>
                <input
                  type="text"
                  className="input"
                  value={roomId}
                  onChange={(e) => setRoomId(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void handleStartScrape()
                  }}
                  placeholder={
                    showDetails
                      ? t('liveStd.k1554')
                      : t('liveStd.k1553')
                  }
                  style={{ flex: 1 }}
                  disabled={loading}
                />
                <button
                  type="button"
                  onClick={() => void handleStartScrape()}
                  className="btn btn-primary"
                  disabled={loading || !roomId.trim()}
                  style={{ fontSize: 13, padding: '0 22px', whiteSpace: 'nowrap' }}
                >
                  {loading
                    ? (showDetails ? t('liveStd.k1552') : t('liveStd.k1551'))
                    : (showDetails ? t('liveStd.k1550') : t('liveStd.k1549'))}
                </button>
              </div>
            </div>

            {/* 快捷切换：我添加/监控的直播间历史 */}
            {savedRooms.length > 0 && (
              <div style={{ marginTop: 14, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>
                  {showDetails ? t('liveStd.k1548') : t('liveStd.k1547')}
                </span>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                  {savedRooms.map((sr) => {
                    const isSelected = sr.room_id === roomId
                    return (
                      <div
                        key={sr.room_id}
                        style={{
                          display: 'inline-flex',
                          alignItems: 'center',
                          background: isSelected ? 'rgba(59, 130, 246, 0.15)' : 'var(--bg3)',
                          border: `1px solid ${isSelected ? 'var(--primary)' : 'var(--line)'}`,
                          borderRadius: 6,
                          fontSize: 12,
                          overflow: 'hidden',
                        }}
                      >
                        <button
                          type="button"
                          onClick={() => {
                            setRoomId(sr.room_id)
                            void fetchAnalytics(sr.room_id)
                          }}
                          style={{
                            padding: '4px 8px',
                            border: 'none',
                            background: 'transparent',
                            color: isSelected ? 'var(--primary)' : 'var(--fg)',
                            cursor: 'pointer',
                            fontWeight: isSelected ? 700 : 500,
                          }}
                          title={showDetails ? t('liveStd.k1546', { v0: sr.anchor_name, v1: sr.room_id }) : t('liveStd.k1544', { v0: sr.anchor_name || t('liveStd.k1545') })}
                        >
                          {showDetails ? `${sr.anchor_name} · ${sr.room_id.slice(-6)}` : (sr.anchor_name || t('liveStd.k1543'))}
                        </button>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation()
                            setSavedRooms(removeMonitoredRoom(sr.room_id))
                          }}
                          style={{
                            padding: '4px 6px',
                            border: 'none',
                            background: 'transparent',
                            color: 'var(--fg3)',
                            cursor: 'pointer',
                            fontSize: 11,
                          }}
                          title={showDetails ? t('liveStd.k1542') : t('liveStd.k1541')}
                        >
                          ✕
                        </button>
                      </div>
                    )
                  })}
                </div>
              </div>
            )}

            {/* 错误或异常提示 */}
            {error && (
              <div style={{
                marginTop: 14,
                padding: '12px 16px',
                borderRadius: 8,
                background: 'rgba(239, 68, 68, 0.1)',
                border: '1px solid rgba(239, 68, 68, 0.25)',
                color: '#ef4444',
                fontSize: 13,
                lineHeight: 1.5,
              }}>
                <strong>⚠️ {showDetails ? t('liveStd.k1509') : t('liveStd.k1508')}</strong> {error}
              </div>
            )}

            {/* 加载中提示 */}
            {loading && (
              <div style={{
                marginTop: 14,
                padding: '18px 16px',
                textAlign: 'center',
                borderRadius: 8,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
                color: 'var(--fg2)',
              }}>
                <div style={{ fontSize: 22, marginBottom: 6 }}>⏳</div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)', marginBottom: 4 }}>
                  {showDetails ? t('liveStd.k1540') : t('liveStd.k1539')}
                </div>
                <div style={{ fontSize: 12 }}>
                  {showDetails
                    ? t('liveStd.k1538')
                    : t('liveStd.k1537')}
                </div>
              </div>
            )}
          </div>

          {/* 途径 2：关注后的主播直播间列表（一键选取小黄车） */}
          <div className="card" style={{ padding: 20 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ fontSize: 16 }}>⭐</span>
                <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: 'var(--fg)' }}>
                  {showDetails ? t('liveStd.k1536', { v0: followedRooms.length }) : t('liveStd.k1535', { v0: followedRooms.length })}
                </h3>
                {showDetails && (
                  <span style={{ fontSize: 12, color: 'var(--fg2)' }}>
                    {t('liveStd.k1534')}
                  </span>
                )}
              </div>

              <button
                type="button"
                onClick={() => void loadFollowFeed()}
                disabled={loadingFollowed}
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: '5px 12px' }}
              >
                {loadingFollowed ? t('liveStd.k1533') : (showDetails ? t('liveStd.k1532') : t('liveStd.k1531'))}
              </button>
            </div>

            {loadingFollowed && followedRooms.length === 0 ? (
              <div style={{ padding: '24px 0', textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                {t('liveStd.k1530')}
              </div>
            ) : followedRooms.length === 0 ? (
              <div style={{
                padding: '24px 16px',
                textAlign: 'center',
                background: 'var(--bg2)',
                borderRadius: 8,
                border: '1px dashed var(--line)',
                color: 'var(--fg2)',
                fontSize: 13,
              }}>
                <span>{t('liveStd.k1529')}</span>
                <span style={{ marginLeft: 8, color: 'var(--fg3)' }}>
                  {t('liveStd.k1528')}
                </span>
              </div>
            ) : (
              <div style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))',
                gap: 12,
              }}>
                {followedRooms.map((room) => {
                  const isCurrent = room.room_id === roomId
                  const hasGoods = room.cart?.has_commerce_goods || room.cart?.show_cart
                  return (
                    <div
                      key={room.room_id}
                      style={{
                        padding: 12,
                        borderRadius: 10,
                        background: isCurrent ? 'rgba(59, 130, 246, 0.08)' : 'var(--bg2)',
                        border: `1px solid ${isCurrent ? 'var(--primary)' : 'var(--line)'}`,
                        display: 'flex',
                        alignItems: 'center',
                        gap: 12,
                        transition: 'all 0.15s ease',
                      }}
                    >
                      <img
                        src={room.cover || room.owner?.nickname || 'https://p3-pc.douyinpic.com/img/aweme-avatar/tos-cn-i-0813/avatar.jpeg'}
                        alt=""
                        referrerPolicy="no-referrer"
                        style={{
                          width: 44,
                          height: 44,
                          borderRadius: 22,
                          objectFit: 'cover',
                          border: '2px solid rgba(239, 68, 68, 0.4)',
                          flexShrink: 0,
                        }}
                      />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                          <strong style={{ fontSize: 13, color: 'var(--fg)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {room.owner?.nickname || t('liveStd.k1527')}
                          </strong>
                          <span style={{
                            padding: '1px 5px',
                            borderRadius: 4,
                            fontSize: 10,
                            fontWeight: 700,
                            background: 'rgba(239, 68, 68, 0.15)',
                            color: '#ef4444',
                          }}>
                            {t('liveStd.k1526')}
                          </span>
                        </div>
                        <div style={{
                          fontSize: 11,
                          color: 'var(--fg2)',
                          marginTop: 2,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}>
                          {room.title || t('liveStd.k1525')}
                        </div>
                        <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                          {t('liveStd.k1524')} {room.user_count || 0} {t('liveStd.k1194')}
                          {hasGoods && <span style={{ marginLeft: 6, color: '#10b981', fontWeight: 600 }}>{t('liveStd.k1523')}</span>}
                        </div>
                      </div>

                      <button
                        type="button"
                        onClick={() => {
                          setRoomId(room.room_id)
                          void fetchAnalytics(room.room_id)
                        }}
                        disabled={loading}
                        className="btn btn-primary"
                        style={{
                          padding: '6px 12px',
                          fontSize: 12,
                          whiteSpace: 'nowrap',
                          flexShrink: 0,
                        }}
                      >
                        {showDetails ? t('liveStd.k1522') : t('liveStd.k1521')}
                      </button>
                    </div>
                  )
                })}
              </div>
            )}
          </div>

          {/* 商业推广通栏广告位 */}
          <AdBanner slotId="cart_top_banner" compact />

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={
              showDetails
                ? t('liveStd.k1520')
                : t('liveStd.k1519')
            }
            readyHint={
              showDetails
                ? t('liveStd.k1518', { v0: data?.room_id, v1: data?.products?.length ?? 0 })
                : t('liveStd.k1517', { v0: data?.products?.length ?? 0 })
            }
          />
        </div>
      )}

      {/* ======================================================== 第 2 步：销量梯队筛选与爆品排行 ======================================================== */}
      {step === 'rank' && (
        <div className="wiz-panel-stage">
          {showDetails ? (
            <StepStageBanner
              stepNumber={2}
              title={t('liveStd.k1516')}
              subtitle={t('liveStd.k1515')}
              actions={
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '5px 12px' }}
                    disabled={loading || !data?.room_id}
                    onClick={() => {
                      if (data?.room_id) void fetchAnalytics(data.room_id)
                    }}
                  >
                    {loading ? t('liveStd.k1512') : t('liveStd.k1514')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '5px 12px' }}
                    onClick={() => setStep('pick')}
                  >
                    {t('liveStd.k1513')}
                  </button>
                </div>
              }
            />
          ) : (
            <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' }}>
              {data && (
                <button
                  type="button"
                  className="btn btn-primary"
                  style={{ fontSize: 12, padding: '5px 12px', background: '#10b981', borderColor: '#10b981', opacity: exporting ? 0.7 : 1 }}
                  disabled={exporting}
                  onClick={() => void handleExportCsv()}
                >
                  {exporting ? t('liveStd.k1448') : t('liveStd.k1386')}
                </button>
              )}
              <button
                type="button"
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: '5px 12px' }}
                disabled={loading || !data?.room_id}
                onClick={() => {
                  if (data?.room_id) void fetchAnalytics(data.room_id)
                }}
              >
                {loading ? t('liveStd.k1512') : t('liveStd.k1511')}
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: '5px 12px' }}
                onClick={() => setStep('pick')}
              >
                {t('liveStd.k1510')}
              </button>
            </div>
          )}

          {error && (
            <div style={{
              padding: '12px 16px',
              borderRadius: 8,
              background: 'rgba(239, 68, 68, 0.1)',
              border: '1px solid rgba(239, 68, 68, 0.25)',
              color: '#ef4444',
              fontSize: 13,
            }}>
              <strong>⚠️ {showDetails ? t('liveStd.k1509') : t('liveStd.k1508')}</strong> {error}
            </div>
          )}

          {loading ? (
            <div className="card" style={{ padding: 50, textAlign: 'center', color: 'var(--fg2)' }}>
              <div style={{ fontSize: 30, marginBottom: 10 }}>⏳</div>
              <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                {showDetails ? t('liveStd.k1507') : t('liveStd.k1506')}
              </div>
              <div style={{ fontSize: 12.5 }}>
                {showDetails
                  ? t('liveStd.k1505')
                  : t('liveStd.k1504')}
              </div>
            </div>
          ) : !data ? (
            <div className="card" style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>
              <div style={{ fontSize: 32, marginBottom: 8 }}>🔍</div>
              <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                {showDetails ? t('liveStd.k1503') : t('liveStd.k1502')}
              </div>
              <button
                type="button"
                className="btn btn-primary"
                style={{ fontSize: 12, padding: '6px 14px', marginTop: 8 }}
                onClick={() => setStep('pick')}
              >
                {showDetails ? t('liveStd.k1501') : t('liveStd.k1500')}
              </button>
            </div>
          ) : (
            <>
              {/* 紧凑当前直播间信息条 */}
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 10,
                  padding: '10px 14px',
                  borderRadius: 10,
                  background: 'var(--bg2)',
                  border: '1px solid var(--line)',
                  fontSize: 12.5,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <strong style={{ color: 'var(--fg)', fontSize: 13.5 }}>
                    🎙️ {data.anchor_name || data.shop_info?.name || t('liveStd.k1499')}
                  </strong>
                  {showDetails && (
                    <span style={{ color: 'var(--fg2)' }}>
                      Room ID: <code>{data.room_id}</code>
                    </span>
                  )}
                  {data.shop_info?.score && (
                    <span style={{ color: 'var(--fg3)' }}>{t('liveStd.k1498')} {data.shop_info.score}</span>
                  )}
                </div>
                <div style={{ fontSize: 12, color: 'var(--fg2)' }}>
                  {t('liveStd.k1497')} <strong>{data.total_products}</strong> {t('liveStd.k1496')} <strong>{data.bestsellers_count}</strong> {t('liveStd.k1495')} {showDetails ? t('liveStd.k1494') : t('liveStd.k1356')} <strong style={{ color: '#10b981' }}>{data.total_gmv_str}</strong>
                </div>
              </div>

              {/* KPI 数据汇总卡片带 (5 大核心指标) */}
              <div style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
                gap: 14,
              }}>
                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? t('liveStd.k1493') : t('liveStd.k1492')}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: 'var(--fg)' }}>
                    {data.total_products} <span style={{ fontSize: 13, fontWeight: 500 }}>{t('liveStd.k1491')}</span>
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      {t('liveStd.k1490')}
                    </div>
                  )}
                </div>

                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? t('liveStd.k1489') : t('liveStd.k1488')}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: '#ef4444' }}>
                    {data.total_sales_str}
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      {t('liveStd.k1487')}
                    </div>
                  )}
                </div>

                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? t('liveStd.k1486') : t('liveStd.k1485')}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: '#10b981' }}>
                    {data.total_gmv_str}
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      {t('liveStd.k1484')}
                    </div>
                  )}
                </div>

                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? t('liveStd.k1483') : t('liveStd.k1482')}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: '#f59e0b' }}>
                    {data.bestsellers_count} <span style={{ fontSize: 13, fontWeight: 500 }}>{t('liveStd.k1405')}</span>
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      {t('liveStd.k1481')}
                    </div>
                  )}
                </div>

                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? t('liveStd.k1480') : t('liveStd.k1479')}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: '#8b5cf6' }}>
                    {data.avg_price_str}
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      {t('liveStd.k1478')}
                    </div>
                  )}
                </div>
              </div>

              {/* 报表统计控制与筛选工具条 */}
              <div className="card" style={{ padding: 20 }}>
                <div style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 14,
                  marginBottom: 16,
                }}>
                  {/* 排序方式 */}
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)' }}>
                      {showDetails ? t('liveStd.k1477') : t('liveStd.k1476')}
                    </span>
                    {(showDetails
                      ? [
                          { key: 'sales_desc', label: t('liveStd.k1475') },
                          { key: 'gmv_desc', label: t('liveStd.k1474') },
                          { key: 'price_desc', label: t('liveStd.k1473') },
                          { key: 'price_asc', label: t('liveStd.k1472') },
                          { key: 'cart_index', label: t('liveStd.k1471') },
                        ]
                      : [
                          { key: 'sales_desc', label: t('liveStd.k1470') },
                          { key: 'gmv_desc', label: t('liveStd.k1469') },
                          { key: 'price_desc', label: t('liveStd.k1468') },
                          { key: 'price_asc', label: t('liveStd.k1467') },
                          { key: 'cart_index', label: t('liveStd.k1466') },
                        ]
                    ).map((s) => (
                      <button
                        key={s.key}
                        type="button"
                        onClick={() => setSortBy(s.key as any)}
                        style={{
                          padding: '5px 12px',
                          borderRadius: 6,
                          fontSize: 12,
                          fontWeight: 600,
                          cursor: 'pointer',
                          border: 'none',
                          background: sortBy === s.key ? 'var(--primary)' : 'var(--bg3)',
                          color: sortBy === s.key ? '#fff' : 'var(--fg2)',
                        }}
                      >
                        {s.label}
                      </button>
                    ))}
                  </div>

                  {/* 搜索框 */}
                  <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                    <input
                      type="text"
                      className="input"
                      value={searchKeyword}
                      onChange={(e) => {
                        setSearchKeyword(e.target.value)
                        setCurrentPage(1)
                      }}
                      placeholder={showDetails ? t('liveStd.k1465') : t('liveStd.k1464')}
                      style={{ width: 220, padding: '6px 12px', fontSize: 12 }}
                    />
                  </div>
                </div>

                {/* 销量梯队快捷筛选 */}
                <div style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                  flexWrap: 'wrap',
                  paddingTop: 12,
                  borderTop: '1px solid var(--line)',
                }}>
                  <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)' }}>
                    {showDetails ? t('liveStd.k1463') : t('liveStd.k1462')}
                  </span>
                  {(showDetails
                    ? [
                        { key: 'all', label: t('liveStd.k1461', { v0: data.total_products }) },
                        { key: 'S', label: t('liveStd.k1460', { v0: tierCounts.S }) },
                        { key: 'A', label: t('liveStd.k1459', { v0: tierCounts.A }) },
                        { key: 'B', label: t('liveStd.k1458', { v0: tierCounts.B }) },
                        { key: 'C', label: t('liveStd.k1457', { v0: tierCounts.C }) },
                      ]
                    : [
                        { key: 'all', label: t('liveStd.k1456', { v0: data.total_products }) },
                        { key: 'S', label: t('liveStd.k1455', { v0: tierCounts.S }) },
                        { key: 'A', label: t('liveStd.k1454', { v0: tierCounts.A }) },
                        { key: 'B', label: t('liveStd.k1453', { v0: tierCounts.B }) },
                        { key: 'C', label: t('liveStd.k1452', { v0: tierCounts.C }) },
                      ]
                  ).map((tier) => (
                    <button
                      key={tier.key}
                      type="button"
                      onClick={() => {
                        setTierFilter(tier.key)
                        setCurrentPage(1)
                      }}
                      style={{
                        padding: '4px 10px',
                        borderRadius: 4,
                        fontSize: 11,
                        fontWeight: 600,
                        cursor: 'pointer',
                        border: '1px solid var(--line)',
                        background: tierFilter === tier.key ? 'rgba(59, 130, 246, 0.15)' : 'transparent',
                        color: tierFilter === tier.key ? '#2563eb' : 'var(--fg2)',
                      }}
                    >
                      {tier.label}
                    </button>
                  ))}
                  <span style={{ fontSize: 11, color: 'var(--fg3)', marginLeft: 'auto' }}>
                    {t('liveStd.k0011')} <strong>{totalItems}</strong> {t('liveStd.k1451')}
                  </span>
                </div>
              </div>

              {/* 销量排行榜数据表格卡片 */}
              <div className="card" style={{ padding: 20 }}>
                <div style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  marginBottom: 14,
                  flexWrap: 'wrap',
                  gap: 10,
                }}>
                  <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>
                    {showDetails
                      ? t('liveStd.k1450', { v0: displayProducts.length })
                      : t('liveStd.k1449', { v0: displayProducts.length })}
                  </h3>

                  <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                    {!showDetails && (
                      <button
                        type="button"
                        onClick={() => void handleExportCsv()}
                        disabled={exporting}
                        className="btn btn-primary"
                        style={{
                          fontSize: 12,
                          padding: '4px 12px',
                          background: '#10b981',
                          borderColor: '#10b981',
                          opacity: exporting ? 0.7 : 1,
                        }}
                      >
                        {exporting ? t('liveStd.k1448') : t('liveStd.k1386')}
                      </button>
                    )}
                    <span style={{ fontSize: 12, color: 'var(--fg2)' }}>{t('liveStd.k1447')}</span>
                    {[20, 50, 100, 0].map((sz) => (
                      <button
                        key={sz}
                        type="button"
                        onClick={() => {
                          setPageSize(sz)
                          setCurrentPage(1)
                        }}
                        style={{
                          padding: '3px 8px',
                          borderRadius: 4,
                          fontSize: 11,
                          fontWeight: 600,
                          cursor: 'pointer',
                          border: 'none',
                          background: pageSize === sz ? 'var(--primary)' : 'var(--bg3)',
                          color: pageSize === sz ? '#fff' : 'var(--fg2)',
                        }}
                      >
                        {sz === 0 ? t('liveStd.k0819') : t('liveStd.k1446', { v0: sz })}
                      </button>
                    ))}
                  </div>
                </div>

                {paginatedList.length === 0 ? (
                  <div style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>
                    {t('liveStd.k1445')}
                  </div>
                ) : (
                  <div style={{ overflowX: 'auto' }}>
                    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, textAlign: 'left' }}>
                      <thead>
                        <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 38, color: 'var(--fg2)' }}>
                          <th style={{ padding: '8px 12px', width: 70, textAlign: 'center' }}>{t('liveStd.k1444')}</th>
                          <th style={{ padding: '8px 10px', width: 70 }}>{t('liveStd.k1443')}</th>
                          <th style={{ padding: '8px 10px' }}>{showDetails ? t('liveStd.k1442') : t('liveStd.k1441')}</th>
                          <th style={{ padding: '8px 10px', textAlign: 'right', width: 100 }}>{t('liveStd.k1398')}</th>
                          <th style={{ padding: '8px 10px', textAlign: 'right', width: 120 }}>{showDetails ? t('liveStd.k1357') : t('liveStd.k1440')}</th>
                          <th style={{ padding: '8px 10px', textAlign: 'right', width: 130 }}>{showDetails ? t('liveStd.k1439') : t('liveStd.k1356')}</th>
                          {showDetails && <th style={{ padding: '8px 10px', width: 90, textAlign: 'center' }}>{t('liveStd.k1438')}</th>}
                          {showDetails && <th style={{ padding: '8px 10px', width: 120 }}>{t('liveStd.k1437')}</th>}
                          <th style={{ padding: '8px 12px', width: 140, textAlign: 'right' }}>{t('liveStd.k1436')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {paginatedList.map((p) => {
                          const isTop1 = p.rank === 1
                          const isTop2 = p.rank === 2
                          const isTop3 = p.rank === 3

                          return (
                            <tr
                              key={p.product_id || p.rank}
                              onClick={() => setSelectedProduct(p)}
                              style={{
                                borderBottom: '1px solid var(--line)',
                                height: 52,
                                cursor: 'pointer',
                                background: isTop1
                                  ? 'rgba(239, 68, 68, 0.04)'
                                  : isTop2
                                  ? 'rgba(249, 115, 22, 0.04)'
                                  : isTop3
                                  ? 'rgba(234, 179, 8, 0.04)'
                                  : 'transparent',
                              }}
                            >
                              <td style={{ padding: '8px 12px', textAlign: 'center' }}>
                                {isTop1 ? (
                                  <span style={{ fontSize: 16 }}>🥇</span>
                                ) : isTop2 ? (
                                  <span style={{ fontSize: 16 }}>🥈</span>
                                ) : isTop3 ? (
                                  <span style={{ fontSize: 16 }}>🥉</span>
                                ) : (
                                  <span style={{
                                    display: 'inline-block',
                                    width: 22,
                                    height: 22,
                                    lineHeight: '22px',
                                    borderRadius: 11,
                                    background: 'var(--bg3)',
                                    color: 'var(--fg2)',
                                    fontWeight: 700,
                                    fontSize: 11,
                                  }}>
                                    {p.rank}
                                  </span>
                                )}
                              </td>

                              <td style={{ padding: '8px 10px' }}>
                                <div style={{
                                  width: 44,
                                  height: 44,
                                  borderRadius: 6,
                                  overflow: 'hidden',
                                  background: 'var(--bg3)',
                                  display: 'flex',
                                  alignItems: 'center',
                                  justifyContent: 'center',
                                  border: '1px solid var(--line)',
                                }}>
                                  {p.cover ? (
                                    <img
                                      src={p.cover}
                                      alt=""
                                      referrerPolicy="no-referrer"
                                      style={{ width: '100%', height: '100%', objectFit: 'cover' }}
                                    />
                                  ) : (
                                    <span style={{ fontSize: 20 }}>{getCategoryEmoji(p.category)}</span>
                                  )}
                                </div>
                              </td>

                              <td style={{ padding: '8px 10px' }}>
                                <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 2 }}>
                                  <span style={{
                                    padding: '1px 5px',
                                    borderRadius: 3,
                                    fontSize: 10,
                                    fontWeight: 700,
                                    color: '#fff',
                                    background: p.tier_color,
                                  }}>
                                    {p.tier_tag}
                                  </span>
                                  <span style={{ fontWeight: 600, color: 'var(--fg)', lineHeight: 1.3 }}>
                                    {p.title}
                                  </span>
                                </div>
                                {showDetails ? (
                                  <div style={{ fontSize: 11, color: 'var(--fg3)', display: 'flex', gap: 10 }}>
                                    <span>ID: <code>{p.product_id}</code></span>
                                    <span>{t('liveStd.k1435')}{p.cart_index}</span>
                                    {p.category && <span>{t('liveStd.k1434')} {p.category}</span>}
                                  </div>
                                ) : (
                                  (p.shop_name || p.category) && (
                                    <div style={{ fontSize: 11, color: 'var(--fg3)', display: 'flex', gap: 8 }}>
                                      {p.shop_name && <span>{p.shop_name}</span>}
                                      {p.category && <span>· {p.category}</span>}
                                    </div>
                                  )
                                )}
                              </td>

                              <td style={{ padding: '8px 10px', textAlign: 'right', fontWeight: 700, color: 'var(--fg)' }}>
                                {p.price_str}
                              </td>

                              <td style={{ padding: '8px 10px', textAlign: 'right' }}>
                                <span style={{
                                  fontWeight: 800,
                                  color: isTop1 ? '#ef4444' : isTop2 ? '#f97316' : isTop3 ? '#eab308' : 'var(--fg)',
                                  fontSize: 13,
                                }}>
                                  {p.sales_str}
                                </span>
                              </td>

                              <td style={{ padding: '8px 10px', textAlign: 'right', fontWeight: 600, color: '#10b981' }}>
                                {p.gmv_str}
                              </td>

                              {showDetails && (
                                <td style={{ padding: '8px 10px', textAlign: 'center' }}>
                                  <span style={{
                                    padding: '2px 6px',
                                    borderRadius: 4,
                                    fontSize: 11,
                                    background: p.in_stock ? 'rgba(16, 185, 129, 0.12)' : 'rgba(239, 68, 68, 0.12)',
                                    color: p.in_stock ? '#10b981' : '#ef4444',
                                    fontWeight: 600,
                                  }}>
                                    {p.stock_state}
                                  </span>
                                </td>
                              )}

                              {showDetails && (
                                <td style={{ padding: '8px 10px', color: 'var(--fg2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                  {p.shop_name}
                                </td>
                              )}

                              <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                                <div style={{ display: 'inline-flex', gap: 6 }}>
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation()
                                      setSelectedProduct(p)
                                    }}
                                    className="btn btn-secondary"
                                    style={{ padding: '4px 8px', fontSize: 11 }}
                                    title={showDetails ? t('liveStd.k1433') : t('liveStd.k1432')}
                                  >
                                    {showDetails ? t('liveStd.k1431') : t('liveStd.k1430')}
                                  </button>
                                  <a
                                    href={safeExternalUrl(getPcMallUrl(p.title))}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    onClick={(e) => e.stopPropagation()}
                                    className="btn btn-primary"
                                    style={{
                                      padding: '4px 8px',
                                      fontSize: 11,
                                      textDecoration: 'none',
                                      display: 'inline-flex',
                                      alignItems: 'center',
                                      gap: 2,
                                    }}
                                    title={t('liveStd.k1429')}
                                  >
                                    {t('liveStd.k1428')}
                                  </a>
                                </div>
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                )}

                {/* Pagination Controls */}
                {pageSize > 0 && totalPages > 1 && (
                  <div style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    marginTop: 16,
                    paddingTop: 14,
                    borderTop: '1px solid var(--line)',
                    flexWrap: 'wrap',
                    gap: 10,
                  }}>
                    <div style={{ fontSize: 12, color: 'var(--fg2)' }}>
                      {t('liveStd.k1153')} <strong>{currentPage}</strong> / {totalPages} {t('liveStd.k1427')} {totalItems} {t('liveStd.k1426')}
                    </div>

                    <div style={{ display: 'flex', gap: 6 }}>
                      <button
                        type="button"
                        onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                        disabled={currentPage <= 1}
                        className="btn btn-secondary"
                        style={{ fontSize: 11, padding: '4px 10px' }}
                      >
                        {t('liveStd.k0988')}
                      </button>

                      {Array.from({ length: Math.min(5, totalPages) }, (_, i) => {
                        let pageNum = i + 1
                        if (totalPages > 5 && currentPage > 3) {
                          pageNum = currentPage - 3 + i
                          if (pageNum > totalPages) pageNum = totalPages - (4 - i)
                        }
                        return (
                          <button
                            key={pageNum}
                            type="button"
                            onClick={() => setCurrentPage(pageNum)}
                            style={{
                              width: 28,
                              height: 28,
                              borderRadius: 4,
                              fontSize: 12,
                              fontWeight: 600,
                              cursor: 'pointer',
                              border: 'none',
                              background: currentPage === pageNum ? 'var(--primary)' : 'var(--bg3)',
                              color: currentPage === pageNum ? '#fff' : 'var(--fg2)',
                            }}
                          >
                            {pageNum}
                          </button>
                        )
                      })}

                      <button
                        type="button"
                        onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
                        disabled={currentPage >= totalPages}
                        className="btn btn-secondary"
                        style={{ fontSize: 11, padding: '4px 10px' }}
                      >
                        {t('liveStd.k0987')}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </>
          )}

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={t('liveStd.k1425')}
            readyHint={
              showDetails
                ? t('liveStd.k1424', { v0: displayProducts.length })
                : t('liveStd.k1423', { v0: displayProducts.length })
            }
          />
        </div>
      )}

      {/* ======================================================== 第 3 步：导出数据与 AI 复盘联动 ======================================================== */}
      {step === 'export' && (
        <div className="wiz-panel-stage">
          {showDetails ? (
            <StepStageBanner
              stepNumber={3}
              title={t('liveStd.k1422')}
              subtitle={t('liveStd.k1421')}
              actions={
                data ? (
                  <button
                    type="button"
                    onClick={() => void handleExportCsv()}
                    disabled={exporting}
                    className="btn btn-primary"
                    style={{
                      fontSize: 12,
                      padding: '6px 14px',
                      background: '#10b981',
                      borderColor: '#10b981',
                      opacity: exporting ? 0.7 : 1,
                    }}
                  >
                    {exporting ? t('liveStd.k1419') : t('liveStd.k1420')}
                  </button>
                ) : undefined
              }
            />
          ) : data ? (
            <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' }}>
              <button
                type="button"
                onClick={() => void handleExportCsv()}
                disabled={exporting}
                className="btn btn-primary"
                style={{
                  fontSize: 12,
                  padding: '6px 14px',
                  background: '#10b981',
                  borderColor: '#10b981',
                  opacity: exporting ? 0.7 : 1,
                }}
              >
                {exporting ? t('liveStd.k1419') : t('liveStd.k1386')}
              </button>
            </div>
          ) : null}

          {!data ? (
            <div className="card" style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>
              {showDetails ? t('liveStd.k1418') : t('liveStd.k1417')}
            </div>
          ) : (
            <>
              {/* 本场选品洞察与 S 级爆品速览 */}
              <div className="card" style={{ padding: 20 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 14 }}>
                  <div>
                    <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
                      {showDetails ? t('liveStd.k1416') : t('liveStd.k1415')}
                    </h3>
                    <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4 }}>
                      {t('liveStd.k1414')}<strong>{data.anchor_name || data.shop_info?.name || t('liveStd.k1413')}</strong>
                      {showDetails && (
                        <>
                          {' '}· Room ID: <code>{data.room_id}</code>
                        </>
                      )}
                    </div>
                  </div>
                  {showDetails && (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      style={{ fontSize: 12, padding: '5px 12px' }}
                      onClick={() => handleCopy(data.room_id, 'handoff_room')}
                    >
                      {copiedId === 'handoff_room' ? t('liveStd.k1412') : t('liveStd.k1411')}
                    </button>
                  )}
                </div>

                {/* GMV & 梯队分布摘要 */}
                <div className="grid equal-4" style={{ gap: 10, marginBottom: 16 }}>
                  <div style={{ padding: '12px 14px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? t('liveStd.k1410') : t('liveStd.k1356')}</div>
                    <div style={{ fontSize: 20, fontWeight: 800, color: '#10b981', marginTop: 2 }}>{data.total_gmv_str}</div>
                  </div>
                  <div style={{ padding: '12px 14px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? t('liveStd.k1409') : t('liveStd.k1408')}</div>
                    <div style={{ fontSize: 20, fontWeight: 800, color: '#ef4444', marginTop: 2 }}>{data.total_sales_str}</div>
                  </div>
                  <div style={{ padding: '12px 14px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? t('liveStd.k1407') : t('liveStd.k1406')}</div>
                    <div style={{ fontSize: 20, fontWeight: 800, color: '#f59e0b', marginTop: 2 }}>
                      {data.total_products} / {data.bestsellers_count} {t('liveStd.k1405')}
                    </div>
                  </div>
                  <div style={{ padding: '12px 14px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? t('liveStd.k1404') : t('liveStd.k1403')}</div>
                    <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)', marginTop: 6 }}>
                      🔴{tierCounts.S} · 🟠{tierCounts.A} · 🔵{tierCounts.B} · ⚪{tierCounts.C}
                    </div>
                  </div>
                </div>

                {/* Top S 级 / TOP 爆款速览列表 */}
                <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginBottom: 8 }}>
                  🔥 {showDetails
                    ? t('liveStd.k1400', { v0: tierCounts.S > 0 ? t('liveStd.k1402', { v0: topHighlightProducts.length }) : t('liveStd.k1401', { v0: topHighlightProducts.length }) })
                    : t('liveStd.k1399', { v0: topHighlightProducts.length })}
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 10 }}>
                  {topHighlightProducts.map((p) => (
                    <div
                      key={p.product_id || p.rank}
                      onClick={() => setSelectedProduct(p)}
                      style={{
                        padding: 12,
                        borderRadius: 8,
                        background: 'var(--bg2)',
                        border: '1px solid var(--line)',
                        cursor: 'pointer',
                        display: 'flex',
                        gap: 10,
                        alignItems: 'center',
                      }}
                    >
                      <div style={{
                        width: 46,
                        height: 46,
                        borderRadius: 6,
                        overflow: 'hidden',
                        background: 'var(--bg3)',
                        flexShrink: 0,
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        border: '1px solid var(--line)',
                      }}>
                        {p.cover ? (
                          <img src={p.cover} alt="" referrerPolicy="no-referrer" style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
                        ) : (
                          <span style={{ fontSize: 20 }}>{getCategoryEmoji(p.category)}</span>
                        )}
                      </div>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 2 }}>
                          <span style={{
                            padding: '1px 5px',
                            borderRadius: 3,
                            fontSize: 10,
                            fontWeight: 700,
                            color: '#fff',
                            background: p.tier_color,
                          }}>
                            #{p.rank} {p.tier_tag}
                          </span>
                          <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {p.title}
                          </span>
                        </div>
                        <div style={{ fontSize: 11.5, color: 'var(--fg2)', display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                          <span>{t('liveStd.k1398')} <strong>{p.price_str}</strong></span>
                          <span style={{ color: '#ef4444', fontWeight: 700 }}>{t('liveStd.k1397')} {p.sales_str}</span>
                          <span style={{ color: '#10b981', fontWeight: 700 }}>{showDetails ? 'GMV' : t('liveStd.k1396')} {p.gmv_str}</span>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* CSV 导出与下游分析工作台一键联动 */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 14 }}>
                <div className="card" style={{ padding: 20, display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: 12 }}>
                  <div>
                    <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                      {showDetails ? t('liveStd.k1387') : t('liveStd.k1395')}
                    </div>
                    <p style={{ margin: 0, fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.55 }}>
                      {showDetails ? (
                        <>
                          {t('liveStd.k1394')} <code>{data.room_id}</code>{t('liveStd.k1393')} <strong>{data.total_products}</strong>{' '}
                          {t('liveStd.k1392')}
                        </>
                      ) : (
                        <>
                          {t('liveStd.k1391')} <strong>{data.total_products}</strong> {t('liveStd.k1390')}
                        </>
                      )}
                    </p>
                  </div>
                  <div>
                    <button
                      type="button"
                      onClick={() => void handleExportCsv()}
                      disabled={exporting}
                      className="btn btn-primary"
                      style={{
                        fontSize: 13,
                        padding: '8px 18px',
                        background: '#10b981',
                        borderColor: '#10b981',
                        opacity: exporting ? 0.7 : 1,
                      }}
                    >
                      {exporting
                        ? (showDetails ? t('liveStd.k1389') : t('liveStd.k1388'))
                        : (showDetails ? t('liveStd.k1387') : t('liveStd.k1386'))}
                    </button>
                  </div>
                </div>

                <div className="card" style={{ padding: 20, display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: 12 }}>
                  <div>
                    <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                      {showDetails ? t('liveStd.k1385') : t('liveStd.k1384')}
                    </div>
                    <p style={{ margin: 0, fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.55 }}>
                      {showDetails
                        ? t('liveStd.k1383')
                        : t('liveStd.k1382')}
                    </p>
                  </div>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      className="btn btn-primary"
                      style={{ fontSize: 12.5, padding: '7px 14px' }}
                      onClick={() => {
                        window.location.hash = '#/plugins/commerce.insights.suite?tab=analytics'
                      }}
                    >
                      {showDetails ? t('liveStd.k1381') : t('liveStd.k1380')}
                    </button>
                  </div>
                </div>

                <div className="card" style={{ padding: 20, display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: 12 }}>
                  <div>
                    <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                      {showDetails ? t('liveStd.k1379') : t('liveStd.k1378')}
                    </div>
                    <p style={{ margin: 0, fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.55 }}>
                      {showDetails
                        ? t('liveStd.k1377')
                        : t('liveStd.k1376')}
                    </p>
                  </div>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      className="btn btn-primary"
                      style={{ fontSize: 12.5, padding: '7px 14px' }}
                      onClick={() => {
                        window.location.hash = '#/plugins/commerce.insights.suite?tab=reports'
                      }}
                    >
                      {showDetails ? t('liveStd.k1375') : t('liveStd.k1374')}
                    </button>
                  </div>
                </div>
              </div>
            </>
          )}

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            readyHint={
              showDetails
                ? t('liveStd.k1373')
                : t('liveStd.k1372')
            }
            finishAction={
              <button
                type="button"
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: '6px 14px' }}
                onClick={() => setStep('pick')}
              >
                {showDetails ? t('liveStd.k1371') : t('liveStd.k1370')}
              </button>
            }
          />
        </div>
      )}

      {/* 商品详情全景弹窗 (真实数据通道) */}
      {selectedProduct && (
        <div style={{
          position: 'fixed',
          top: 0,
          left: 0,
          right: 0,
          bottom: 0,
          background: 'rgba(0, 0, 0, 0.65)',
          zIndex: 'var(--z-modal)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: 20,
        }}>
          <div style={{
            background: 'var(--bg)',
            borderRadius: 14,
            width: '100%',
            maxWidth: 680,
            maxHeight: '90vh',
            display: 'flex',
            flexDirection: 'column',
            overflow: 'hidden',
            boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.3)',
            border: '1px solid var(--line)',
          }}>
            {/* Header */}
            <div style={{
              padding: '16px 20px',
              borderBottom: '1px solid var(--line)',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                <span style={{ fontSize: 18 }}>🛍️</span>
                <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
                  {showDetails ? t('liveStd.k1369', { v0: selectedProduct.rank }) : t('liveStd.k1368', { v0: selectedProduct.rank })}
                </h3>
                {showDetails && (
                  <span style={{
                    padding: '2px 8px',
                    borderRadius: 6,
                    fontSize: 11,
                    fontWeight: 700,
                    background: 'rgba(139, 92, 246, 0.15)',
                    color: '#7c3aed',
                    border: '1px solid rgba(139, 92, 246, 0.3)',
                  }}>
                    {t('liveStd.k1367')}
                  </span>
                )}
              </div>
              <button
                onClick={() => setSelectedProduct(null)}
                style={{
                  background: 'transparent',
                  border: 'none',
                  fontSize: 20,
                  cursor: 'pointer',
                  color: 'var(--fg2)',
                  padding: 4,
                }}
              >
                ✕
              </button>
            </div>

            {/* Sub-Header Tabs */}
            <div style={{
              display: 'flex',
              gap: 8,
              borderBottom: '1px solid var(--line)',
              padding: '0 20px',
              background: 'var(--bg2)',
            }}>
              <button
                type="button"
                onClick={() => setModalTab('overview')}
                style={{
                  padding: '10px 14px',
                  border: 'none',
                  background: 'transparent',
                  fontSize: 13,
                  fontWeight: modalTab === 'overview' ? 700 : 500,
                  color: modalTab === 'overview' ? 'var(--primary)' : 'var(--fg2)',
                  borderBottom: modalTab === 'overview' ? '2px solid var(--primary)' : '2px solid transparent',
                  cursor: 'pointer',
                }}
              >
                {showDetails ? t('liveStd.k1366') : t('liveStd.k1365')}
              </button>
              <button
                type="button"
                onClick={() => setModalTab('attrs')}
                style={{
                  padding: '10px 14px',
                  border: 'none',
                  background: 'transparent',
                  fontSize: 13,
                  fontWeight: modalTab === 'attrs' ? 700 : 500,
                  color: modalTab === 'attrs' ? 'var(--primary)' : 'var(--fg2)',
                  borderBottom: modalTab === 'attrs' ? '2px solid var(--primary)' : '2px solid transparent',
                  cursor: 'pointer',
                }}
              >
                {showDetails ? t('liveStd.k1364') : t('liveStd.k1363')} ({detailData?.attributes ? detailData.attributes.length : (loadingDetail ? '...' : 0)})
              </button>
              <button
                type="button"
                onClick={() => setModalTab('gallery')}
                style={{
                  padding: '10px 14px',
                  border: 'none',
                  background: 'transparent',
                  fontSize: 13,
                  fontWeight: modalTab === 'gallery' ? 700 : 500,
                  color: modalTab === 'gallery' ? 'var(--primary)' : 'var(--fg2)',
                  borderBottom: modalTab === 'gallery' ? '2px solid var(--primary)' : '2px solid transparent',
                  cursor: 'pointer',
                }}
              >
                {showDetails ? t('liveStd.k1362') : t('liveStd.k1361')} ({detailData?.images ? detailData.images.length : (loadingDetail ? '...' : 0)})
              </button>
            </div>

            {/* Body */}
            <div style={{ padding: 20, overflowY: 'auto', flex: 1 }}>
              {/* Top Summary Card */}
              <div style={{ display: 'flex', gap: 16, marginBottom: 16 }}>
                <div style={{
                  width: 90,
                  height: 90,
                  borderRadius: 12,
                  overflow: 'hidden',
                  background: 'var(--bg3)',
                  flexShrink: 0,
                  border: '1px solid var(--line)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                }}>
                  {selectedProduct.cover ? (
                    <img
                      src={selectedProduct.cover}
                      alt=""
                      referrerPolicy="no-referrer"
                      style={{ width: '100%', height: '100%', objectFit: 'cover' }}
                    />
                  ) : (
                    <span style={{ fontSize: 36 }}>{getCategoryEmoji(selectedProduct.category)}</span>
                  )}
                </div>

                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: 'flex', gap: 6, marginBottom: 6, flexWrap: 'wrap' }}>
                    <span style={{
                      padding: '2px 8px',
                      borderRadius: 4,
                      fontSize: 11,
                      fontWeight: 700,
                      color: '#fff',
                      background: selectedProduct.tier_color,
                    }}>
                      {selectedProduct.tier_tag}
                    </span>
                    <span style={{
                      padding: '2px 8px',
                      borderRadius: 4,
                      fontSize: 11,
                      background: 'var(--bg3)',
                      color: 'var(--fg2)',
                    }}>
                      {selectedProduct.category || t('liveStd.k1360')}
                    </span>
                    <span style={{
                      padding: '2px 8px',
                      borderRadius: 4,
                      fontSize: 11,
                      background: selectedProduct.in_stock ? 'rgba(16,185,129,0.1)' : 'rgba(239,68,68,0.1)',
                      color: selectedProduct.in_stock ? '#10b981' : '#ef4444',
                      fontWeight: 600,
                    }}>
                      {selectedProduct.stock_state}
                    </span>
                  </div>

                  <h4 style={{ margin: '0 0 6px', fontSize: 14, fontWeight: 700, color: 'var(--fg)', lineHeight: 1.4 }}>
                    {selectedProduct.title}
                  </h4>

                  <div style={{ fontSize: 11, color: 'var(--fg2)', display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                    {showDetails && (
                      <div>ID: <code style={{ userSelect: 'all' }}>{selectedProduct.product_id}</code></div>
                    )}
                    <div>{t('liveStd.k1359')} <strong style={{ color: 'var(--fg)' }}>{selectedProduct.shop_name}</strong></div>
                  </div>
                </div>
              </div>

              {/* Tab 1: Overview */}
              {modalTab === 'overview' && (
                <div>
                  <div style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
                    gap: 10,
                    background: 'var(--bg3)',
                    padding: 12,
                    borderRadius: 10,
                    border: '1px solid var(--line)',
                    marginBottom: 16,
                  }}>
                    <div style={{ textAlign: 'center' }}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 2 }}>{t('liveStd.k1358')}</div>
                      <div style={{ fontSize: 16, fontWeight: 800, color: '#ef4444' }}>{selectedProduct.price_str}</div>
                    </div>
                    <div style={{ textAlign: 'center' }}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 2 }}>{t('liveStd.k1357')}</div>
                      <div style={{ fontSize: 16, fontWeight: 800, color: '#f59e0b' }}>{selectedProduct.sales_str}</div>
                    </div>
                    <div style={{ textAlign: 'center' }}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 2 }}>{t('liveStd.k1356')}</div>
                      <div style={{ fontSize: 16, fontWeight: 800, color: '#3b82f6' }}>{selectedProduct.gmv_str}</div>
                    </div>
                  </div>

                  <div style={{
                    background: 'var(--bg2)',
                    border: '1px solid var(--line)',
                    borderRadius: 10,
                    padding: '12px 14px',
                    marginBottom: 10,
                    display: 'flex',
                    gap: 14,
                    alignItems: 'center',
                  }}>
                    {qrCodeUrl ? (
                      <div style={{
                        background: '#fff',
                        padding: 6,
                        borderRadius: 6,
                        display: 'inline-flex',
                        flexDirection: 'column',
                        alignItems: 'center',
                        flexShrink: 0,
                      }}>
                        <img src={qrCodeUrl} alt={t('liveStd.k1355')} style={{ width: 88, height: 88, display: 'block' }} />
                        <span style={{ fontSize: 10, color: '#666', marginTop: 2 }}>{t('liveStd.k1354')}</span>
                      </div>
                    ) : null}

                    <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.6, flex: 1 }}>
                      <div style={{ fontWeight: 700, color: 'var(--fg)', marginBottom: 4 }}>
                        {t('liveStd.k1353')}
                      </div>
                      <div>• <strong>{t('liveStd.k1352')}</strong>{t('liveStd.k1351')}</div>
                      <div>• <strong>{t('liveStd.k1350')}</strong>{t('liveStd.k1349')}</div>
                    </div>
                  </div>
                </div>
              )}

              {/* Tab 2: Official Attributes */}
              {modalTab === 'attrs' && (
                <div>
                  {loadingDetail ? (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                      {t('liveStd.k1348')}
                    </div>
                  ) : detailData && detailData.attributes && detailData.attributes.length > 0 ? (
                    <div>
                      {showDetails && (
                        <div style={{
                          marginBottom: 10,
                          fontSize: 11,
                          color: '#7c3aed',
                          background: 'rgba(139, 92, 246, 0.08)',
                          padding: '6px 10px',
                          borderRadius: 6,
                        }}>
                          {t('liveStd.k1347')}
                        </div>
                      )}
                      <div style={{ overflowX: 'auto' }}>
                        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                          <tbody>
                            {detailData.attributes.map((attr, idx) => (
                              <tr
                                key={idx}
                                style={{
                                  borderBottom: '1px solid var(--line)',
                                  background: idx % 2 === 0 ? 'var(--bg3)' : 'transparent',
                                }}
                              >
                                <td style={{
                                  padding: '8px 12px',
                                  width: 130,
                                  fontWeight: 600,
                                  color: 'var(--fg2)',
                                  verticalAlign: 'top',
                                }}>
                                  {attr.name}
                                </td>
                                <td style={{
                                  padding: '8px 12px',
                                  color: 'var(--fg)',
                                  lineHeight: 1.5,
                                }}>
                                  {attr.value}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  ) : (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                      {t('liveStd.k1346')}<br />
                      {t('liveStd.k1345')}
                    </div>
                  )}
                </div>
              )}

              {/* Tab 3: Gallery */}
              {modalTab === 'gallery' && (
                <div>
                  {loadingDetail ? (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                      {t('liveStd.k1344')}
                    </div>
                  ) : detailData && detailData.images && detailData.images.length > 0 ? (
                    <div>
                      {previewImage ? (
                        <div style={{ marginBottom: 14, textAlign: 'center' }}>
                          <img
                            src={previewImage}
                            alt=""
                            referrerPolicy="no-referrer"
                            style={{
                              maxWidth: '100%',
                              maxHeight: 280,
                              borderRadius: 8,
                              border: '1px solid var(--line)',
                              objectFit: 'contain',
                            }}
                          />
                        </div>
                      ) : null}

                      <div style={{
                        display: 'grid',
                        gridTemplateColumns: 'repeat(auto-fill, minmax(88px, 1fr))',
                        gap: 8,
                      }}>
                        {detailData.images.map((imgUrl, i) => (
                          <div
                            key={i}
                            onClick={() => setPreviewImage(imgUrl)}
                            style={{
                              height: 88,
                              borderRadius: 8,
                              overflow: 'hidden',
                              border: `2px solid ${previewImage === imgUrl ? 'var(--primary)' : 'var(--line)'}`,
                              cursor: 'pointer',
                              background: 'var(--bg3)',
                            }}
                          >
                            <img
                              src={imgUrl}
                              alt=""
                              referrerPolicy="no-referrer"
                              style={{ width: '100%', height: '100%', objectFit: 'cover' }}
                            />
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                      {t('liveStd.k1343')}
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Footer Buttons */}
            <div style={{
              padding: '14px 20px',
              borderTop: '1px solid var(--line)',
              background: 'var(--bg2)',
              display: 'flex',
              justifyContent: 'flex-end',
              gap: 10,
              alignItems: 'center',
            }}>
              <button
                type="button"
                onClick={() => handleCopy(getPcMallUrl(selectedProduct.title), 'pc_url')}
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: '7px 14px' }}
              >
                {copiedId === 'pc_url' ? t('liveStd.k1342') : t('liveStd.k1341')}
              </button>

              <a
                href={safeExternalUrl(getPcMallUrl(selectedProduct.title))}
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-primary"
                style={{
                  fontSize: 12,
                  padding: '7px 16px',
                  textDecoration: 'none',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 4,
                }}
              >
                {t('liveStd.k1340')}
              </a>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
