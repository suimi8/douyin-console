import QRCode from 'qrcode'
import { useState, useEffect, useMemo, useCallback } from 'react'
import { api, getConsoleToken } from '../api'
import { usePermissions } from '../hooks/usePermissions'
import { useAccount } from '../AccountContext'
import AdBanner from './AdBanner'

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
  const { isAdmin } = usePermissions()
  const { activeAccountId } = useAccount()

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
      console.warn('获取关注开播列表失败:', err)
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
    } catch (e) {
      console.warn('解析直播间URL异常:', e)
    }
    return raw
  }

  // Fetch Cart Analytics (100% Real Douyin Data)
  const fetchAnalytics = useCallback(async (targetRoom: string) => {
    const cleanRid = targetRoom.trim()
    if (!cleanRid) {
      setError('请输入带货直播间链接或 19 位 Room ID')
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
        const anchor = res.anchor_name || res.shop_info?.name || '带货主播'
        const title = res.products?.[0]?.title
          ? `在售 ${res.total_products} 款商品 (含 ${res.products[0].title.slice(0, 14)}...)`
          : `直播间 ${cleanRid}`
        const item: MonitoredRoom = {
          room_id: cleanRid,
          title,
          anchor_name: anchor,
          ts: Date.now(),
        }
        setSavedRooms(saveMonitoredRoom(item))
      } else {
        setData(null)
        setError(res?.note || (res as any)?.error || '未能获取该直播间小黄车数据（可能当前未开播或未挂载小黄车）')
      }
    } catch (err: any) {
      setData(null)
      setError(err?.message || '抓取小黄车全量商品失败')
    } finally {
      setLoading(false)
    }
  }, [activeAccountId])

  // Handle manual start click
  const handleStartScrape = async (targetInput?: string) => {
    const raw = (targetInput ?? roomId).trim()
    if (!raw) {
      setError('请输入带货直播间链接或 19 位 Room ID')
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
      setError(err?.message || '解析或抓取失败')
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
    if (c.includes('服饰') || c.includes('女装')) return '👗'
    if (c.includes('美妆') || c.includes('个护')) return '💄'
    if (c.includes('食品') || c.includes('生鲜')) return '🍎'
    if (c.includes('数码') || c.includes('家电')) return '🎧'
    if (c.includes('家居') || c.includes('日用')) return '🧴'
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
      alert('请先抓取目标直播间数据后再导出')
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
        alert(`导出失败: ${msg}`)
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
      alert(`导出出错: ${e.message || String(e)}`)
    } finally {
      setExporting(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* 头部控制与房间添加卡片 */}
      <div className="card" style={{ padding: 24 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 16 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
              <h2 style={{ margin: 0, fontSize: 20, fontWeight: 800, color: 'var(--fg)' }}>
                🛍️ 直播小黄车全量商品透视与统计 (真实数据)
              </h2>
              <span style={{
                padding: '2px 8px',
                borderRadius: 6,
                fontSize: 12,
                fontWeight: 700,
                background: 'rgba(59, 130, 246, 0.15)',
                color: '#2563eb',
              }}>
                {isAdmin ? '官方插件 · live.cart.ranker' : '官方精选插件 · 真实小黄车'}
              </span>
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
                  🟢 抖音官方实时数据 (Room ID: {data.room_id})
                </span>
              )}
            </div>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)', lineHeight: 1.5 }}>
              直连抖音官方小黄车接口 · 全量抓取在售商品 · 真实销量与预估销售额排行 · 绝无虚假模拟数据
            </p>
          </div>

          <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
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
              🛍️ 浏览自营好物专区 ↗
            </button>
            {data && (
              <button
                onClick={handleExportCsv}
                disabled={exporting}
                className="btn btn-primary"
                style={{
                  fontSize: 13,
                  padding: '8px 18px',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                  background: '#10b981',
                  borderColor: '#10b981',
                  opacity: exporting ? 0.7 : 1,
                }}
              >
                {exporting ? '⏳ 正在导出真实商品表...' : '📥 导出全量商品销售报表 (CSV)'}
              </button>
            )}
          </div>
        </div>

        {/* 途径 1：手动添加/输入直播间 */}
        <div style={{
          marginTop: 18,
          paddingTop: 16,
          borderTop: '1px solid var(--line)',
          display: 'flex',
          gap: 12,
          alignItems: 'center',
          flexWrap: 'wrap',
        }}>
          <div style={{ display: 'flex', gap: 8, flex: 1, minWidth: 300 }}>
            <input
              type="text"
              className="input"
              value={roomId}
              onChange={(e) => setRoomId(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void handleStartScrape()
              }}
              placeholder="输入目标直播间链接 (如 live.douyin.com/xxx) 或 19 位真实 Room ID..."
              style={{ flex: 1 }}
              disabled={loading}
            />
            <button
              onClick={() => handleStartScrape()}
              className="btn btn-primary"
              disabled={loading || !roomId.trim()}
              style={{ fontSize: 13, padding: '0 22px', whiteSpace: 'nowrap' }}
            >
              {loading ? '正在全量抓取真实小黄车...' : '🚀 开始全量抓取并排行'}
            </button>
          </div>
        </div>

        {/* 快捷切换：我添加/监控的直播间历史 */}
        {savedRooms.length > 0 && (
          <div style={{ marginTop: 14, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>
              📌 我添加的监控直播间:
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
                      title={`点击立即透视 ${sr.anchor_name} (${sr.room_id})`}
                    >
                      {sr.anchor_name} · {sr.room_id.slice(-6)}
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
                      title="从监控列表中移除"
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
            <strong>⚠️ 抓取反馈:</strong> {error}
          </div>
        )}
      </div>

      {/* 途径 2：关注后的主播直播间列表（一键选取小黄车） */}
      <div className="card" style={{ padding: 20 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 16 }}>⭐</span>
            <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: 'var(--fg)' }}>
              我的关注开播主播 ({followedRooms.length})
            </h3>
            <span style={{ fontSize: 12, color: 'var(--fg2)' }}>
              从您关注的主播中一键直通小黄车商品库
            </span>
          </div>

          <button
            onClick={() => void loadFollowFeed()}
            disabled={loadingFollowed}
            className="btn btn-secondary"
            style={{ fontSize: 12, padding: '5px 12px' }}
          >
            {loadingFollowed ? '⏳ 正在同步关注列表...' : '🔄 刷新关注开播动态'}
          </button>
        </div>

        {loadingFollowed && followedRooms.length === 0 ? (
          <div style={{ padding: '24px 0', textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
            ⏳ 正在获取您关注的主播实时开播状态...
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
            <span>当前登录账号关注的主播暂未开播。</span>
            <span style={{ marginLeft: 8, color: 'var(--fg3)' }}>
              您可以在上方输入框直接粘贴任意带货直播间链接（如东方甄选、三只羊等），或者在手机抖音上关注带货达人后刷新本列表。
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
                        {room.owner?.nickname || '关注的主播'}
                      </strong>
                      <span style={{
                        padding: '1px 5px',
                        borderRadius: 4,
                        fontSize: 10,
                        fontWeight: 700,
                        background: 'rgba(239, 68, 68, 0.15)',
                        color: '#ef4444',
                      }}>
                        🔴 直播中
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
                      {room.title || '正在直播带货'}
                    </div>
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                      👥 在线: {room.user_count || 0} 人
                      {hasGoods && <span style={{ marginLeft: 6, color: '#10b981', fontWeight: 600 }}>🛍️ 挂车在售</span>}
                    </div>
                  </div>

                  <button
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
                    🛒 透视小黄车
                  </button>
                </div>
              )
            })}
          </div>
        )}
      </div>

      {/* 商业推广通栏广告位与自营好物联动 */}
      <AdBanner slotId="cart_top_banner" compact />

      {/* 无数据时的引导卡片 (真实空状态，拒绝假数据) */}
      {!data && !loading && !error && (
        <div className="card" style={{
          padding: 48,
          textAlign: 'center',
          background: 'var(--bg2)',
          border: '1px dashed var(--line)',
        }}>
          <div style={{ fontSize: 44, marginBottom: 12 }}>🔍</div>
          <h3 style={{ fontSize: 18, fontWeight: 700, margin: '0 0 8px 0', color: 'var(--fg)' }}>
            请添加或选择带货直播间开始透视
          </h3>
          <p style={{ fontSize: 13, color: 'var(--fg2)', maxWidth: 540, margin: '0 auto 20px', lineHeight: 1.6 }}>
            本系统已全面切换为 100% 真实数据通道，严禁出现任何虚假演示数据。<br />
            请在上方输入框<strong>输入任意带货直播间链接或 19 位 Room ID</strong>，或者直接从上方<strong>【我的关注开播主播】</strong>中一键直通。
          </p>
        </div>
      )}

      {/* 加载中状态 */}
      {loading && (
        <div className="card" style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>
          <div style={{ fontSize: 32, marginBottom: 12 }}>⏳</div>
          <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
            正在直连抖音官方接口抓取全量小黄车商品...
          </div>
          <div style={{ fontSize: 13 }}>
            系统正在自动穿透分页拉取商品清单、真实在售标价与累计成交销量，请稍候。
          </div>
        </div>
      )}

      {/* 数据展示区 (只有真实数据时才渲染) */}
      {data && (
        <>
          {/* KPI 数据汇总卡片带 (5 大核心指标) */}
          <div style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
            gap: 14,
          }}>
            <div className="card" style={{ padding: 18 }}>
              <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>📦 小黄车在售商品总数</div>
              <div style={{ fontSize: 24, fontWeight: 800, color: 'var(--fg)' }}>
                {data.total_products} <span style={{ fontSize: 13, fontWeight: 500 }}>件</span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                全量分页扫描 · 真实在售款数
              </div>
            </div>

            <div className="card" style={{ padding: 18 }}>
              <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>🔥 全场累计总销量</div>
              <div style={{ fontSize: 24, fontWeight: 800, color: '#ef4444' }}>
                {data.total_sales_str}
              </div>
              <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                小黄车在售商品历史累积成交
              </div>
            </div>

            <div className="card" style={{ padding: 18 }}>
              <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>💰 预估带货总额 (GMV)</div>
              <div style={{ fontSize: 24, fontWeight: 800, color: '#10b981' }}>
                {data.total_gmv_str}
              </div>
              <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                基于现标价与销量的加权总成交
              </div>
            </div>

            <div className="card" style={{ padding: 18 }}>
              <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>🌟 核心爆款单品数</div>
              <div style={{ fontSize: 24, fontWeight: 800, color: '#f59e0b' }}>
                {data.bestsellers_count} <span style={{ fontSize: 13, fontWeight: 500 }}>款</span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                单品销量突破 1000 件
              </div>
            </div>

            <div className="card" style={{ padding: 18 }}>
              <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>🏷️ 商品平均客单价</div>
              <div style={{ fontSize: 24, fontWeight: 800, color: '#8b5cf6' }}>
                {data.avg_price_str}
              </div>
              <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                全店挂车有效单价均值
              </div>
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
                <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)' }}>排序规则:</span>
                {[
                  { key: 'sales_desc', label: '🔥 销量从高到低 (TOP 1..N)' },
                  { key: 'gmv_desc', label: '💰 预估销售额最高' },
                  { key: 'price_desc', label: '💵 单价从高到低' },
                  { key: 'price_asc', label: '🏷️ 单价从低到高' },
                  { key: 'cart_index', label: '📑 小黄车原序' },
                ].map((s) => (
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
                  placeholder="搜索商品标题 / 店铺 / ID..."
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
              <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)' }}>梯队筛选:</span>
              {[
                { key: 'all', label: `全部商品 (${data.total_products})` },
                { key: 'S', label: '🔴 超级爆款 (销量 ≥ 1万)' },
                { key: 'A', label: '🟠 主力热销 (销量 ≥ 3000)' },
                { key: 'B', label: '🔵 潜力推荐 (销量 ≥ 800)' },
                { key: 'C', label: '⚪ 常规平销 (< 800)' },
              ].map((t) => (
                <button
                  key={t.key}
                  type="button"
                  onClick={() => {
                    setTierFilter(t.key)
                    setCurrentPage(1)
                  }}
                  style={{
                    padding: '4px 10px',
                    borderRadius: 4,
                    fontSize: 11,
                    fontWeight: 600,
                    cursor: 'pointer',
                    border: '1px solid var(--line)',
                    background: tierFilter === t.key ? 'rgba(59, 130, 246, 0.15)' : 'transparent',
                    color: tierFilter === t.key ? '#2563eb' : 'var(--fg2)',
                  }}
                >
                  {t.label}
                </button>
              ))}
              <span style={{ fontSize: 11, color: 'var(--fg3)', marginLeft: 'auto' }}>
                共匹配到 <strong>{totalItems}</strong> 款商品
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
                🏆 小黄车真实商品销量排行数据表 ({displayProducts.length} 款)
              </h3>

              <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                <span style={{ fontSize: 12, color: 'var(--fg2)' }}>每页显示:</span>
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
                    {sz === 0 ? '显示全部' : `${sz} 条`}
                  </button>
                ))}
              </div>
            </div>

            {paginatedList.length === 0 ? (
              <div style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>
                暂无匹配商品。您可以清空筛选词或重新选择/输入带货直播间。
              </div>
            ) : (
              <div style={{ overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, textAlign: 'left' }}>
                  <thead>
                    <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 38, color: 'var(--fg2)' }}>
                      <th style={{ padding: '8px 12px', width: 70, textAlign: 'center' }}>排名</th>
                      <th style={{ padding: '8px 10px', width: 70 }}>主图</th>
                      <th style={{ padding: '8px 10px' }}>商品信息 (标题 / ID)</th>
                      <th style={{ padding: '8px 10px', textAlign: 'right', width: 100 }}>售价</th>
                      <th style={{ padding: '8px 10px', textAlign: 'right', width: 120 }}>累计销量</th>
                      <th style={{ padding: '8px 10px', textAlign: 'right', width: 130 }}>预估销售额 (GMV)</th>
                      <th style={{ padding: '8px 10px', width: 90, textAlign: 'center' }}>库存状态</th>
                      <th style={{ padding: '8px 10px', width: 120 }}>所属店铺</th>
                      <th style={{ padding: '8px 12px', width: 130, textAlign: 'right' }}>操作</th>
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
                          style={{
                            borderBottom: '1px solid var(--line)',
                            height: 52,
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
                            <div style={{ fontSize: 11, color: 'var(--fg3)', display: 'flex', gap: 10 }}>
                              <span>ID: <code>{p.product_id}</code></span>
                              <span>序号: #{p.cart_index}</span>
                              {p.category && <span>类目: {p.category}</span>}
                            </div>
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

                          <td style={{ padding: '8px 10px', color: 'var(--fg2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {p.shop_name}
                          </td>

                          <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                            <div style={{ display: 'inline-flex', gap: 6 }}>
                              <button
                                onClick={() => setSelectedProduct(p)}
                                className="btn btn-secondary"
                                style={{ padding: '4px 8px', fontSize: 11 }}
                                title="查看商品真实规格与图文参数"
                              >
                                详情
                              </button>
                              <a
                                href={getPcMallUrl(p.title)}
                                target="_blank"
                                rel="noreferrer"
                                className="btn btn-primary"
                                style={{
                                  padding: '4px 8px',
                                  fontSize: 11,
                                  textDecoration: 'none',
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: 2,
                                }}
                                title="在电脑端抖音商城中直达该商品购买页面"
                              >
                                直达 ↗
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
                  第 <strong>{currentPage}</strong> / {totalPages} 页 (共 {totalItems} 款商品)
                </div>

                <div style={{ display: 'flex', gap: 6 }}>
                  <button
                    onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                    disabled={currentPage <= 1}
                    className="btn btn-secondary"
                    style={{ fontSize: 11, padding: '4px 10px' }}
                  >
                    上一页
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
                    onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
                    disabled={currentPage >= totalPages}
                    className="btn btn-secondary"
                    style={{ fontSize: 11, padding: '4px 10px' }}
                  >
                    下一页
                  </button>
                </div>
              </div>
            )}
          </div>
        </>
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
          zIndex: 9999,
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
                  商品全量透视 (排名 #{selectedProduct.rank})
                </h3>
                {isAdmin && (
                  <span style={{
                    padding: '2px 8px',
                    borderRadius: 6,
                    fontSize: 11,
                    fontWeight: 700,
                    background: 'rgba(139, 92, 246, 0.15)',
                    color: '#7c3aed',
                    border: '1px solid rgba(139, 92, 246, 0.3)',
                  }}>
                    🛡️ 管理员诊断: Web BFF 通道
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
                📊 核心指标与概览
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
                📋 官方规格属性 ({detailData?.attributes ? detailData.attributes.length : (loadingDetail ? '...' : 0)})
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
                🖼️ 高清画册/详情图 ({detailData?.images ? detailData.images.length : (loadingDetail ? '...' : 0)})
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
                      {selectedProduct.category || '综合商品'}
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
                    <div>ID: <code style={{ userSelect: 'all' }}>{selectedProduct.product_id}</code></div>
                    <div>店铺: <strong style={{ color: 'var(--fg)' }}>{selectedProduct.shop_name}</strong></div>
                  </div>
                </div>
              </div>

              {/* Tab 1: Overview */}
              {modalTab === 'overview' && (
                <div>
                  <div style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(3, 1fr)',
                    gap: 10,
                    background: 'var(--bg3)',
                    padding: 12,
                    borderRadius: 10,
                    border: '1px solid var(--line)',
                    marginBottom: 16,
                  }}>
                    <div style={{ textAlign: 'center' }}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 2 }}>商品售价</div>
                      <div style={{ fontSize: 16, fontWeight: 800, color: '#ef4444' }}>{selectedProduct.price_str}</div>
                    </div>
                    <div style={{ textAlign: 'center' }}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 2 }}>累计销量</div>
                      <div style={{ fontSize: 16, fontWeight: 800, color: '#f59e0b' }}>{selectedProduct.sales_str}</div>
                    </div>
                    <div style={{ textAlign: 'center' }}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 2 }}>预估销售额</div>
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
                        <img src={qrCodeUrl} alt="手机扫码" style={{ width: 88, height: 88, display: 'block' }} />
                        <span style={{ fontSize: 10, color: '#666', marginTop: 2 }}>手机扫码购买</span>
                      </div>
                    ) : null}

                    <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.6, flex: 1 }}>
                      <div style={{ fontWeight: 700, color: 'var(--fg)', marginBottom: 4 }}>
                        📱 快捷直达与手机购买通道
                      </div>
                      <div>• <strong>电脑浏览器</strong>：点击下方【🛍️ 抖音商城直达】即可直接进入官方商品页面。</div>
                      <div>• <strong>手机端购买</strong>：使用手机抖音 App 扫描左侧二维码即可直达下单。</div>
                    </div>
                  </div>
                </div>
              )}

              {/* Tab 2: Official Attributes */}
              {modalTab === 'attrs' && (
                <div>
                  {loadingDetail ? (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                      ⏳ 正在拉取官方扩展规格参数...
                    </div>
                  ) : detailData && detailData.attributes && detailData.attributes.length > 0 ? (
                    <div>
                      {isAdmin && (
                        <div style={{
                          marginBottom: 10,
                          fontSize: 11,
                          color: '#7c3aed',
                          background: 'rgba(139, 92, 246, 0.08)',
                          padding: '6px 10px',
                          borderRadius: 6,
                        }}>
                          🛡️ [管理员专享] 接口数据源: POST /aweme/v2/shop/promotion/pack/detail/ (官方真实 BFF 链路)
                        </div>
                      )}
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
                  ) : (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                      暂无官方下发的规格属性或该商品已被主播下架。<br />
                      您可点击右下角【🛍️ 抖音商城直达】在电脑端查看完整商品详情。
                    </div>
                  )}
                </div>
              )}

              {/* Tab 3: Gallery */}
              {modalTab === 'gallery' && (
                <div>
                  {loadingDetail ? (
                    <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                      ⏳ 正在读取官方高清大图与详情图集...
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
                      官方暂未返回该商品扩展轮播大图，可点击【🛍️ 抖音商城直达】查看。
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
                {copiedId === 'pc_url' ? '✓ 已复制商城链接' : '📋 复制电脑商城链接'}
              </button>

              <a
                href={getPcMallUrl(selectedProduct.title)}
                target="_blank"
                rel="noreferrer"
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
                🛍️ 抖音商城直达 ↗
              </a>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
