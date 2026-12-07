import QRCode from 'qrcode'
import { useState, useEffect, useMemo, useCallback } from 'react'
import { api, getConsoleToken } from '../api'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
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
        if ((res.products?.length ?? 0) > 0) {
          setStep('rank')
        }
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
      toast.warn('请先抓取目标直播间数据后再导出')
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
        toast.error(`导出失败: ${msg}`)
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
      toast.error(`导出出错: ${e.message || String(e)}`)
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
              title: '选取带货直播间抓取商品',
              desc: '输入直播间链接/Room ID，或从历史监控/关注主播一键抓取小黄车',
              done: hasFetchedProducts,
              badge: data?.products?.length ? `${data.products.length} 件商品` : '待抓取',
            },
            {
              id: 'rank',
              title: '销量梯队筛选与爆品排行',
              desc: '浏览 5 大核心 KPI，按 S/A/B/C 销量梯队筛选排序并透视商品详情',
              done: displayProducts.length > 0,
              badge: data?.bestsellers_count ? `爆品 ${data.bestsellers_count}` : `${displayProducts.length} 款`,
              lockReason: '请先在第 1 步选择直播间并抓取小黄车商品榜单',
            },
            {
              id: 'export',
              title: '导出数据与 AI 复盘联动',
              desc: '复核 S 级爆款与 GMV 汇总，导出 CSV 报表并一键跳转数据分析/AI 复盘',
              unlocked: hasFetchedProducts,
              done: hasFetchedProducts,
              badge: '可导出',
              lockReason: '请先在第 1 步完成直播间商品抓取',
            },
          ]
        : [
            {
              id: 'pick',
              title: '选择直播间',
              desc: '粘贴直播间链接，或点选我关注的开播主播',
              done: hasFetchedProducts,
              badge: data?.products?.length ? `${data.products.length} 款商品` : '待选择',
            },
            {
              id: 'rank',
              title: '查看热销榜单',
              desc: '按销量和预估销售额排行，快速找出爆款商品',
              done: displayProducts.length > 0,
              badge: data?.bestsellers_count ? `爆款 ${data.bestsellers_count} 款` : `${displayProducts.length} 款`,
              lockReason: '请先在第 1 步选择一个直播间',
            },
            {
              id: 'export',
              title: '导出表格',
              desc: '查看本场热销总结，一键导出表格文件保存',
              unlocked: hasFetchedProducts,
              done: hasFetchedProducts,
              badge: '可导出',
              lockReason: '请先在第 1 步选择直播间并加载商品榜单',
            },
          ],
    [showDetails, hasFetchedProducts, data?.products?.length, data?.bestsellers_count, displayProducts.length],
  )

  return (
    <div className="wiz-shell">
      {/* 紧凑顶部标题卡片 */}
      <div className="card" style={{ padding: '16px 20px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <h2 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: 'var(--fg)' }}>
                {showDetails ? '🛍️ 直播小黄车全量商品透视与统计 (真实数据)' : '🛍️ 直播带货热销榜'}
              </h2>
              {showDetails && (
                <span style={{
                  padding: '2px 8px',
                  borderRadius: 6,
                  fontSize: 12,
                  fontWeight: 700,
                  background: 'rgba(59, 130, 246, 0.15)',
                  color: '#2563eb',
                }}>
                  官方插件 · live.cart.ranker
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
                    ? `🟢 抖音官方实时数据 (Room ID: ${data.room_id})`
                    : `🟢 当前：${data.anchor_name || data.shop_info?.name || '已选直播间'} · ${data.total_products} 款商品`}
                </span>
              )}
            </div>
            <p style={{ margin: '6px 0 0', fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.45 }}>
              {showDetails
                ? '直连抖音官方小黄车接口 · 3 步完成「选直播间抓取 → 梯队爆品排行 → CSV 导出与 AI 复盘联动」'
                : '3 步看清直播间卖得最好的商品：选择直播间 → 查看热销榜单 → 导出表格'}
            </p>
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
              🛍️ 浏览自营好物专区 ↗
            </button>
          </div>
        </div>
      </div>

      {/* 3 步顺序向导导航条 */}
      <StepWizardBar
        title={showDetails ? '直播间小黄车爆品榜 · 分步选品向导' : '3 步查看直播热销榜'}
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
      />

      {/* ======================================================== 第 1 步：选取带货直播间抓取商品 ======================================================== */}
      {step === 'pick' && (
        <div className="wiz-panel-stage">
          {showDetails ? (
            <StepStageBanner
              stepNumber={1}
              title="选取带货直播间抓取商品"
              subtitle="粘贴抖音带货直播间链接或 19 位 Room ID，或从历史监控、关注开播主播中一键抓取（抓取成功后自动进入第 2 步排行）"
            />
          ) : (
            <SimpleGuideBox
              title="第 1 步 · 选择直播间"
              tip="把抖音带货直播间的分享链接粘贴到下方点「查看热销榜」，或者直接点击下方你关注的正在开播的主播。"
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
                      ? '输入目标直播间链接 (如 live.douyin.com/xxx) 或 19 位真实 Room ID...'
                      : '粘贴抖音带货直播间分享链接...'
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
                    ? (showDetails ? '正在全量抓取真实小黄车...' : '正在加载热销榜...')
                    : (showDetails ? '🚀 开始全量抓取并排行' : '🔍 查看热销榜')}
                </button>
              </div>
            </div>

            {/* 快捷切换：我添加/监控的直播间历史 */}
            {savedRooms.length > 0 && (
              <div style={{ marginTop: 14, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>
                  {showDetails ? '📌 我添加的监控直播间:' : '📌 最近查看的直播间:'}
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
                          title={showDetails ? `点击立即透视 ${sr.anchor_name} (${sr.room_id})` : `点击查看 ${sr.anchor_name || '该直播间'} 的热销榜`}
                        >
                          {showDetails ? `${sr.anchor_name} · ${sr.room_id.slice(-6)}` : (sr.anchor_name || '带货主播')}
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
                          title={showDetails ? '从监控列表中移除' : '移除记录'}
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
                <strong>⚠️ {showDetails ? '抓取反馈:' : '提示:'}</strong> {error}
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
                  {showDetails ? '正在直连抖音官方接口抓取全量小黄车商品...' : '正在获取直播间热销商品...'}
                </div>
                <div style={{ fontSize: 12 }}>
                  {showDetails
                    ? '系统正在自动穿透分页拉取商品清单、真实在售标价与累计成交销量，完成后将自动进入第 2 步爆品榜。'
                    : '加载完成后将自动进入第 2 步查看热销榜单，请稍候。'}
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
                  {showDetails ? `我的关注开播主播 (${followedRooms.length})` : `我关注的开播主播 (${followedRooms.length})`}
                </h3>
                {showDetails && (
                  <span style={{ fontSize: 12, color: 'var(--fg2)' }}>
                    从您关注的主播中一键直通小黄车商品库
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
                {loadingFollowed ? '⏳ 正在刷新...' : (showDetails ? '🔄 刷新关注开播动态' : '🔄 刷新列表')}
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
                <span>当前关注的主播暂未开播。</span>
                <span style={{ marginLeft: 8, color: 'var(--fg3)' }}>
                  您可以在上方输入框直接粘贴任意带货直播间链接，或者在手机抖音关注带货主播后点击刷新。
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
                        {showDetails ? '🛒 透视小黄车' : '🛒 看热销榜'}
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
                ? '请输入带货直播间链接/Room ID 并点击「开始全量抓取并排行」，或点击关注主播一键透视'
                : '粘贴带货直播间链接点「查看热销榜」，或点击上方关注的开播主播'
            }
            readyHint={
              showDetails
                ? `已抓取 Room ${data?.room_id} 共 ${data?.products?.length ?? 0} 件在售商品，可进入第 2 步查看爆品排行`
                : `已加载 ${data?.products?.length ?? 0} 款热销商品，点击下一步查看排行榜`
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
              title="销量梯队筛选与爆品排行"
              subtitle="结合 5 大核心指标与 S/A/B/C 销量梯队快速定位爆款，点击任意商品即可打开 3 页签官方规格详情"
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
                    {loading ? '⏳ 刷新中...' : '🔄 重新抓取本场'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '5px 12px' }}
                    onClick={() => setStep('pick')}
                  >
                    ← 更换直播间
                  </button>
                </div>
              }
            />
          ) : (
            <SimpleGuideBox
              title="第 2 步 · 查看热销榜单"
              tip="商品已按销量从高到低排好，可以按爆款梯队筛选，点击任意商品查看详情，也可以直接导出表格。"
              action={
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  {data && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      style={{ fontSize: 12, padding: '5px 12px', background: '#10b981', borderColor: '#10b981', opacity: exporting ? 0.7 : 1 }}
                      disabled={exporting}
                      onClick={() => void handleExportCsv()}
                    >
                      {exporting ? '⏳ 导出中...' : '📥 导出表格'}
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
                    {loading ? '⏳ 刷新中...' : '🔄 刷新数据'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '5px 12px' }}
                    onClick={() => setStep('pick')}
                  >
                    ← 换直播间
                  </button>
                </div>
              }
            />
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
              <strong>⚠️ {showDetails ? '抓取反馈:' : '提示:'}</strong> {error}
            </div>
          )}

          {loading ? (
            <div className="card" style={{ padding: 50, textAlign: 'center', color: 'var(--fg2)' }}>
              <div style={{ fontSize: 30, marginBottom: 10 }}>⏳</div>
              <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                {showDetails ? '正在直连抖音官方接口刷新小黄车商品...' : '正在刷新直播间热销商品...'}
              </div>
              <div style={{ fontSize: 12.5 }}>
                {showDetails
                  ? '系统正在自动穿透分页拉取商品清单、真实在售标价与累计成交销量，请稍候。'
                  : '请稍候，马上为你展示最新销量排行。'}
              </div>
            </div>
          ) : !data ? (
            <div className="card" style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>
              <div style={{ fontSize: 32, marginBottom: 8 }}>🔍</div>
              <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                {showDetails ? '尚未抓取直播间小黄车数据' : '还没有加载直播间商品数据'}
              </div>
              <button
                type="button"
                className="btn btn-primary"
                style={{ fontSize: 12, padding: '6px 14px', marginTop: 8 }}
                onClick={() => setStep('pick')}
              >
                {showDetails ? '返回第 1 步选取带货直播间' : '返回第 1 步选择直播间'}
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
                    🎙️ {data.anchor_name || data.shop_info?.name || '当前带货直播间'}
                  </strong>
                  {showDetails && (
                    <span style={{ color: 'var(--fg2)' }}>
                      Room ID: <code>{data.room_id}</code>
                    </span>
                  )}
                  {data.shop_info?.score && (
                    <span style={{ color: 'var(--fg3)' }}>店铺口碑分: {data.shop_info.score}</span>
                  )}
                </div>
                <div style={{ fontSize: 12, color: 'var(--fg2)' }}>
                  在售 <strong>{data.total_products}</strong> 款 · 爆款 <strong>{data.bestsellers_count}</strong> 款 · {showDetails ? '预估 GMV' : '预估销售额'} <strong style={{ color: '#10b981' }}>{data.total_gmv_str}</strong>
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
                    {showDetails ? '📦 小黄车在售商品总数' : '📦 在售商品'}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: 'var(--fg)' }}>
                    {data.total_products} <span style={{ fontSize: 13, fontWeight: 500 }}>件</span>
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      全量分页扫描 · 真实在售款数
                    </div>
                  )}
                </div>

                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? '🔥 全场累计总销量' : '🔥 累计总销量'}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: '#ef4444' }}>
                    {data.total_sales_str}
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      小黄车在售商品历史累积成交
                    </div>
                  )}
                </div>

                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? '💰 预估带货总额 (GMV)' : '💰 预估销售额'}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: '#10b981' }}>
                    {data.total_gmv_str}
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      基于现标价与销量的加权总成交
                    </div>
                  )}
                </div>

                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? '🌟 核心爆款单品数' : '🌟 热销爆款'}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: '#f59e0b' }}>
                    {data.bestsellers_count} <span style={{ fontSize: 13, fontWeight: 500 }}>款</span>
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      单品销量突破 1000 件
                    </div>
                  )}
                </div>

                <div className="card" style={{ padding: 18 }}>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
                    {showDetails ? '🏷️ 商品平均客单价' : '🏷️ 平均单价'}
                  </div>
                  <div style={{ fontSize: 24, fontWeight: 800, color: '#8b5cf6' }}>
                    {data.avg_price_str}
                  </div>
                  {showDetails && (
                    <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                      全店挂车有效单价均值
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
                      {showDetails ? '排序规则:' : '排序:'}
                    </span>
                    {(showDetails
                      ? [
                          { key: 'sales_desc', label: '🔥 销量从高到低 (TOP 1..N)' },
                          { key: 'gmv_desc', label: '💰 预估销售额最高' },
                          { key: 'price_desc', label: '💵 单价从高到低' },
                          { key: 'price_asc', label: '🏷️ 单价从低到高' },
                          { key: 'cart_index', label: '📑 小黄车原序' },
                        ]
                      : [
                          { key: 'sales_desc', label: '🔥 销量最高' },
                          { key: 'gmv_desc', label: '💰 销售额最高' },
                          { key: 'price_desc', label: '💵 价格高到低' },
                          { key: 'price_asc', label: '🏷️ 价格低到高' },
                          { key: 'cart_index', label: '📑 默认顺序' },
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
                      placeholder={showDetails ? '搜索商品标题 / 店铺 / ID...' : '搜索商品名称或店铺...'}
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
                    {showDetails ? '梯队筛选:' : '热度筛选:'}
                  </span>
                  {(showDetails
                    ? [
                        { key: 'all', label: `全部商品 (${data.total_products})` },
                        { key: 'S', label: `🔴 超级爆款 (销量 ≥ 1万 · ${tierCounts.S})` },
                        { key: 'A', label: `🟠 主力热销 (销量 ≥ 3000 · ${tierCounts.A})` },
                        { key: 'B', label: `🔵 潜力推荐 (销量 ≥ 800 · ${tierCounts.B})` },
                        { key: 'C', label: `⚪ 常规平销 (< 800 · ${tierCounts.C})` },
                      ]
                    : [
                        { key: 'all', label: `全部 (${data.total_products})` },
                        { key: 'S', label: `🔴 超级爆款 (${tierCounts.S})` },
                        { key: 'A', label: `🟠 主力热销 (${tierCounts.A})` },
                        { key: 'B', label: `🔵 潜力推荐 (${tierCounts.B})` },
                        { key: 'C', label: `⚪ 常规 (${tierCounts.C})` },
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
                    共 <strong>{totalItems}</strong> 款商品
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
                      ? `🏆 小黄车真实商品销量排行数据表 (${displayProducts.length} 款 · 点击任意行查看详情)`
                      : `🏆 热销商品榜 (${displayProducts.length} 款)`}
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
                        {exporting ? '⏳ 导出中...' : '📥 导出表格'}
                      </button>
                    )}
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
                        {sz === 0 ? '全部' : `${sz} 条`}
                      </button>
                    ))}
                  </div>
                </div>

                {paginatedList.length === 0 ? (
                  <div style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>
                    暂无匹配商品。您可以清空筛选词或切换梯队后重新查看。
                  </div>
                ) : (
                  <div style={{ overflowX: 'auto' }}>
                    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, textAlign: 'left' }}>
                      <thead>
                        <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 38, color: 'var(--fg2)' }}>
                          <th style={{ padding: '8px 12px', width: 70, textAlign: 'center' }}>排名</th>
                          <th style={{ padding: '8px 10px', width: 70 }}>主图</th>
                          <th style={{ padding: '8px 10px' }}>{showDetails ? '商品信息 (标题 / ID)' : '商品名称'}</th>
                          <th style={{ padding: '8px 10px', textAlign: 'right', width: 100 }}>售价</th>
                          <th style={{ padding: '8px 10px', textAlign: 'right', width: 120 }}>{showDetails ? '累计销量' : '预估销量'}</th>
                          <th style={{ padding: '8px 10px', textAlign: 'right', width: 130 }}>{showDetails ? '预估销售额 (GMV)' : '预估销售额'}</th>
                          {showDetails && <th style={{ padding: '8px 10px', width: 90, textAlign: 'center' }}>库存状态</th>}
                          {showDetails && <th style={{ padding: '8px 10px', width: 120 }}>所属店铺</th>}
                          <th style={{ padding: '8px 12px', width: 140, textAlign: 'right' }}>操作</th>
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
                                    <span>序号: #{p.cart_index}</span>
                                    {p.category && <span>类目: {p.category}</span>}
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
                                    title={showDetails ? '查看商品真实规格与图文参数' : '查看商品详情'}
                                  >
                                    {showDetails ? '详情' : '查看详情'}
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
                        type="button"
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
                        下一页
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
            pendingHint="当前筛选条件下无匹配商品，可清空关键词或切换「全部」查看"
            readyHint={
              showDetails
                ? `已锁定 ${displayProducts.length} 款商品榜单，可前往第 3 步导出 CSV 或联动 AI 复盘`
                : `共找到 ${displayProducts.length} 款商品，点击下一步导出表格`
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
              title="导出数据与 AI 复盘联动"
              subtitle="汇总本场带货 S 级爆品与 GMV 洞察，一键导出全量 CSV 报表，或直接跳转小黄车数据分析 / AI 带货复盘报告"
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
                    {exporting ? '⏳ 正在导出...' : '📥 导出全量商品 CSV'}
                  </button>
                ) : undefined
              }
            />
          ) : (
            <SimpleGuideBox
              title="第 3 步 · 导出表格"
              tip="点击「导出表格」即可把本场热销商品保存为表格文件，直接用 Excel 或 WPS 打开查看与分享。"
              action={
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
                    {exporting ? '⏳ 正在导出...' : '📥 导出表格'}
                  </button>
                ) : undefined
              }
            />
          )}

          {!data ? (
            <div className="card" style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>
              {showDetails ? '尚未抓取直播间商品数据，请先返回第 1 步完成抓取。' : '还没有加载直播间商品数据，请先返回第 1 步选择直播间。'}
            </div>
          ) : (
            <>
              {/* 本场选品洞察与 S 级爆品速览 */}
              <div className="card" style={{ padding: 20 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 14 }}>
                  <div>
                    <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
                      {showDetails ? '✨ 本场带货核心洞察与 S 级爆品速览' : '✨ 本场热销总结与爆款速览'}
                    </h3>
                    <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4 }}>
                      主播 / 店铺：<strong>{data.anchor_name || data.shop_info?.name || '带货直播间'}</strong>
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
                      {copiedId === 'handoff_room' ? '✓ 已复制 Room ID' : '📋 复制 Room ID 供下游分析'}
                    </button>
                  )}
                </div>

                {/* GMV & 梯队分布摘要 */}
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(165px, 1fr))', gap: 10, marginBottom: 16 }}>
                  <div style={{ padding: '12px 14px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? '预估带货总额 (GMV)' : '预估销售额'}</div>
                    <div style={{ fontSize: 20, fontWeight: 800, color: '#10b981', marginTop: 2 }}>{data.total_gmv_str}</div>
                  </div>
                  <div style={{ padding: '12px 14px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? '全场累计总销量' : '累计总销量'}</div>
                    <div style={{ fontSize: 20, fontWeight: 800, color: '#ef4444', marginTop: 2 }}>{data.total_sales_str}</div>
                  </div>
                  <div style={{ padding: '12px 14px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? '在售 / 核心爆款' : '在售 / 爆款商品'}</div>
                    <div style={{ fontSize: 20, fontWeight: 800, color: '#f59e0b', marginTop: 2 }}>
                      {data.total_products} / {data.bestsellers_count} 款
                    </div>
                  </div>
                  <div style={{ padding: '12px 14px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? '梯队分布 (S / A / B / C)' : '热度分布'}</div>
                    <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)', marginTop: 6 }}>
                      🔴{tierCounts.S} · 🟠{tierCounts.A} · 🔵{tierCounts.B} · ⚪{tierCounts.C}
                    </div>
                  </div>
                </div>

                {/* Top S 级 / TOP 爆款速览列表 */}
                <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginBottom: 8 }}>
                  🔥 {showDetails
                    ? `${tierCounts.S > 0 ? `S 级超级爆品 TOP ${topHighlightProducts.length}` : `头部销量单品 TOP ${topHighlightProducts.length}`}（点击可查看官方规格弹窗）`
                    : `本场热销爆款 TOP ${topHighlightProducts.length}（点击查看详情）`}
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
                          <span>售价 <strong>{p.price_str}</strong></span>
                          <span style={{ color: '#ef4444', fontWeight: 700 }}>销量 {p.sales_str}</span>
                          <span style={{ color: '#10b981', fontWeight: 700 }}>{showDetails ? 'GMV' : '销售额'} {p.gmv_str}</span>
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
                      {showDetails ? '📥 导出全量商品销售报表 (CSV)' : '📥 导出商品表格'}
                    </div>
                    <p style={{ margin: 0, fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.55 }}>
                      {showDetails ? (
                        <>
                          将当前直播间（Room ID: <code>{data.room_id}</code>）全量 <strong>{data.total_products}</strong>{' '}
                          款商品的售价、累计销量、预估 GMV、梯队标签与店铺信息导出为标准 UTF-8 CSV，可直接导入 Excel / BI 表格二次加工。
                        </>
                      ) : (
                        <>
                          将本场全部 <strong>{data.total_products}</strong> 款热销商品的名称、售价、销量和预估销售额保存为表格文件，可直接用 Excel 或 WPS 打开。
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
                        ? (showDetails ? '⏳ 正在导出真实商品表...' : '⏳ 正在导出表格...')
                        : (showDetails ? '📥 导出全量商品销售报表 (CSV)' : '📥 导出表格')}
                    </button>
                  </div>
                </div>

                <div className="card" style={{ padding: 20, display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: 12 }}>
                  <div>
                    <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                      {showDetails ? '📈 联动 · 小黄车数据分析' : '📈 查看直播数据分析'}
                    </div>
                    <p style={{ margin: 0, fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.55 }}>
                      {showDetails
                        ? '前往「带货综合分析」工作台，结合实时在线人数曲线、弹幕互动速率与礼物转化趋势，交叉诊断本场爆品的流量承接与成交拐点。'
                        : '查看本场直播的人气变化、互动情况和销售趋势，了解什么时候卖得最好。'}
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
                      {showDetails ? '前往小黄车数据分析 ↗' : '去查看数据分析 ↗'}
                    </button>
                  </div>
                </div>

                <div className="card" style={{ padding: 20, display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: 12 }}>
                  <div>
                    <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--fg)', marginBottom: 6 }}>
                      {showDetails ? '📊 联动 · AI 带货复盘报告' : '📊 生成 AI 复盘报告'}
                    </div>
                    <p style={{ margin: 0, fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.55 }}>
                      {showDetails
                        ? '一键进入「AI 复盘诊断周报」，由大模型结合选品梯队结构、高转化卖点与场观数据自动生成结构化复盘诊断报告与优化建议。'
                        : '让 AI 帮你总结这场直播的爆品卖点和改进建议，一键生成易读的复盘报告。'}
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
                      {showDetails ? '前往 AI 带货复盘报告 ↗' : '去生成 AI 复盘 ↗'}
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
                ? '本场小黄车爆品分析已完成，可导出 CSV 或一键进入数据分析与 AI 复盘'
                : '可以点击上方「导出表格」保存数据，或换一个直播间继续查看'
            }
            finishAction={
              <button
                type="button"
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: '6px 14px' }}
                onClick={() => setStep('pick')}
              >
                {showDetails ? '🔄 抓取下一个直播间' : '🔄 查看下一个直播间'}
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
                  {showDetails ? `商品全量透视 (排名 #${selectedProduct.rank})` : `商品详情 (第 ${selectedProduct.rank} 名)`}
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
                {showDetails ? '📊 核心指标与概览' : '📊 商品概览'}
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
                {showDetails ? '📋 官方规格属性' : '📋 商品规格'} ({detailData?.attributes ? detailData.attributes.length : (loadingDetail ? '...' : 0)})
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
                {showDetails ? '🖼️ 高清画册/详情图' : '🖼️ 商品图片'} ({detailData?.images ? detailData.images.length : (loadingDetail ? '...' : 0)})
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
                    {showDetails && (
                      <div>ID: <code style={{ userSelect: 'all' }}>{selectedProduct.product_id}</code></div>
                    )}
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
                      ⏳ 正在加载商品规格参数...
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
                🛍️ 抖音商城直达 ↗
              </a>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
