// 全平台统一媒体素材库组件（支持图片与最高 200MB 视频，按登录账号严格隔离）。
//
// 一次入库、全平台共用：
//   - 小红书工作台内置「📦 素材库」页签 + 「📦 从素材库选图」选择器；
//   - Muse 反代工作台内置「📦 素材库」页签 + 生图/生视频结果一键/自动入库；
//   - 抖音发布工作台（视频 / 图文 / 日常）及后续 B站/快手/视频号均直接从本素材库拉取素材。

import { useCallback, useEffect, useRef, useState } from 'react'
import type { ChangeEvent, CSSProperties, DragEvent } from 'react'
import { ApiError, api, getConsoleToken } from '../api'
import { t, useLang } from '../i18n'
import { getDeviceFingerprint } from '../lib/fingerprint'
import {
  MEDIA_ASSETS_CHANGED_EVENT,
  useMediaUpload,
  type MediaAssetItem,
} from '../MediaUploadContext'
import { toast } from './Toast'

export type { MediaAssetItem }
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorBox,
  Field,
  Input,
  Modal,
  Select,
  Stack,
  StatRow,
  StatTile,
  fmtTime,
} from './ui'

interface MediaAssetStats {
  total: number
  images: number
  videos: number
  total_bytes: number
  by_source?: Record<string, number>
  by_category?: { ai?: number; recording?: number; manual?: number }
  bytes_by_category?: { ai?: number; recording?: number; manual?: number }
}

function getCategoryMeta(): Record<string, { label: string; badge: string }> {
  return {
    ai: { label: t('pubHub.media.cat.ai'), badge: '🤖 AI' },
    recording: { label: t('pubHub.media.cat.recording'), badge: t('pubHub.media.cat.recordingBadge') },
    manual: { label: t('pubHub.media.cat.manual'), badge: t('pubHub.media.cat.manualBadge') },
  }
}

function getSourceLabels(): Record<string, string> {
  return {
    muse_image: t('pubHub.media.src.museImage'),
    muse_video: t('pubHub.media.src.museVideo'),
    auto_edit: t('pubHub.media.src.autoEdit'),
    recording: t('pubHub.media.src.recording'),
    live_record: t('pubHub.media.src.recording'),
    xhs_upload: t('pubHub.media.src.xhsUpload'),
    xhs_ai: t('pubHub.media.src.xhsAi'),
    xhs_cover: t('pubHub.media.src.xhsCover'),
    douyin_upload: t('pubHub.media.src.douyinUpload'),
    bilibili_upload: t('pubHub.media.src.bilibiliUpload'),
    kuaishou_upload: t('pubHub.media.src.kuaishouUpload'),
    wechat_channels_upload: t('pubHub.media.src.wechatUpload'),
    manual: t('pubHub.media.src.manual'),
  }
}

function getSourceFilterOptions() {
  return [
    { value: '', label: t('pubHub.media.opt.all') },
    { value: 'auto_edit', label: t('pubHub.media.opt.autoEdit') },
    { value: 'muse_image', label: t('pubHub.media.opt.museImage') },
    { value: 'muse_video', label: t('pubHub.media.opt.museVideo') },
    { value: 'recording', label: t('pubHub.media.opt.recording') },
    { value: 'douyin_upload', label: t('pubHub.media.opt.douyin') },
    { value: 'xhs_upload', label: t('pubHub.media.opt.xhs') },
    { value: 'xhs_ai', label: t('pubHub.media.opt.xhsAi') },
    { value: 'xhs_cover', label: t('pubHub.media.opt.xhsCover') },
    { value: 'bilibili_upload', label: t('pubHub.media.opt.bilibili') },
    { value: 'kuaishou_upload', label: t('pubHub.media.opt.kuaishou') },
    { value: 'wechat_channels_upload', label: t('pubHub.media.opt.wechat') },
    { value: 'manual', label: t('pubHub.media.opt.manual') },
  ]
}

function buildMediaAuthHeaders(): Record<string, string> {
  const h: Record<string, string> = {}
  const tok = getConsoleToken()
  if (tok) {
    h['X-Console-Token'] = tok
    h.Authorization = `Bearer ${tok}`
  }
  const dfp = getDeviceFingerprint()
  if (dfp) h['X-Device-Fingerprint'] = dfp
  return h
}

function toErr(err: unknown, fallback: string): ApiError {
  if (err instanceof ApiError) return err
  const msg = err instanceof Error ? err.message : fallback
  return new ApiError(0, msg, [msg], 'server')
}

export function fmtBytes(bytes: number): string {
  const b = Number(bytes) || 0
  if (b < 1024) return `${b} B`
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`
  return `${(b / (1024 * 1024)).toFixed(2)} MB`
}

/**
 * 租户隔离媒体预览组件：
 *   - 视频严禁 fetch().blob() 全量拉入内存（避免 200MB 视频引发浏览器 OOM）：
 *     * 网格缩略图优先使用 posterUrl 封面图，失败或缺失时降级为轻量化 video metadata 或占位图标；
 *     * 播放态直接使用 signedUrl（原生 HTTP 206 Range 流式播放，零全量内存占用）。
 *   - 图片优先使用 signedUrl 直连加载，缺失时仅在兜底路径使用带 AbortController 的 Header 鉴权 Blob。
 */
export function MediaAuthPreview(props: {
  kind: 'image' | 'video' | string
  src: string
  signedUrl?: string
  posterUrl?: string
  alt?: string
  controls?: boolean
  style?: CSSProperties
}) {
  useLang()
  const { kind, src, signedUrl, posterUrl, alt = t('pubHub.media.defaultAlt'), controls = false, style } = props
  const [blobUrl, setBlobUrl] = useState('')
  const [failed, setFailed] = useState(false)
  const [posterFailed, setPosterFailed] = useState(false)
  const [signedImgFailed, setSignedImgFailed] = useState(false)
  const [videoThumbFailed, setVideoThumbFailed] = useState(false)

  useEffect(() => {
    setPosterFailed(false)
    setSignedImgFailed(false)
    setVideoThumbFailed(false)
  }, [src, signedUrl, posterUrl, kind])

  const useDirectImage =
    kind !== 'video' &&
    Boolean(
      (signedUrl && !signedImgFailed) ||
        src.startsWith('data:') ||
        src.startsWith('blob:'),
    )

  useEffect(() => {
    // 视频绝不走 fetch().blob() 全量内存加载；已有直连 signedUrl 的图片也无需走 blob fetch
    if (kind === 'video' || useDirectImage) {
      setFailed(false)
      setBlobUrl('')
      return () => {}
    }

    const ac = new AbortController()
    let active = true
    let created = ''
    setFailed(false)
    setBlobUrl('')
    if (!src) return () => {}

    fetch(src, {
      method: 'GET',
      headers: buildMediaAuthHeaders(),
      credentials: 'same-origin',
      signal: ac.signal,
    })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.blob()
      })
      .then((blob) => {
        if (!active) return
        created = URL.createObjectURL(blob)
        setBlobUrl(created)
      })
      .catch((e) => {
        if (!active || (e instanceof DOMException && e.name === 'AbortError')) return
        setFailed(true)
      })

    return () => {
      active = false
      ac.abort()
      if (created) URL.revokeObjectURL(created)
    }
  }, [kind, src, useDirectImage])

  if (kind === 'video') {
    const streamUrl = signedUrl || src
    if (controls) {
      if (!streamUrl) {
        return (
          <div
            style={{
              ...style,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              background: '#0f172a',
              color: 'var(--fg3)',
              fontSize: 12,
            }}
          >
            {t('pubHub.media.noVideoUrl')}
          </div>
        )
      }
      return (
        <video
          src={streamUrl}
          poster={posterUrl && !posterFailed ? posterUrl : undefined}
          controls
          playsInline
          preload="metadata"
          style={{
            background: '#000',
            width: 'auto',
            height: 'auto',
            maxWidth: '100%',
            objectFit: 'contain',
            display: 'block',
            ...style,
          }}
        />
      )
    }

    // 网格缩略图态：优先静态 posterUrl，次选轻量级 signedUrl video(preload="metadata")，兜底干净图标占位
    if (posterUrl && !posterFailed) {
      return (
        <img
          src={posterUrl}
          alt={alt}
          loading="lazy"
          onError={() => setPosterFailed(true)}
          style={style}
        />
      )
    }
    if (signedUrl && !videoThumbFailed) {
      return (
        <video
          src={signedUrl}
          muted
          playsInline
          preload="metadata"
          onError={() => setVideoThumbFailed(true)}
          style={{ background: '#000', objectFit: 'contain', ...style }}
        />
      )
    }
    return (
      <div
        style={{
          ...style,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          gap: 4,
          background: 'linear-gradient(135deg, #0f172a, #1e293b)',
          color: '#cbd5e1',
          fontSize: 12,
        }}
      >
        <span style={{ fontSize: 26 }} aria-hidden="true">🎬</span>
        <span>{t('pubHub.media.videoAsset')}</span>
      </div>
    )
  }

  if (useDirectImage) {
    const imgSrc = signedUrl && !signedImgFailed ? signedUrl : src
    return (
      <img
        src={imgSrc}
        alt={alt}
        loading="lazy"
        onError={() => {
          if (signedUrl && !signedImgFailed) setSignedImgFailed(true)
          else setFailed(true)
        }}
        style={style}
      />
    )
  }

  if (failed) {
    return (
      <div
        style={{
          ...style,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: 'var(--bg3)',
          color: 'var(--fg3)',
          fontSize: 11.5,
        }}
      >
        {t('pubHub.media.loadFailed')}
      </div>
    )
  }

  if (!blobUrl) {
    return (
      <div
        style={{
          ...style,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: 'var(--bg3)',
          color: 'var(--fg3)',
          fontSize: 11.5,
        }}
      >
        {t('pubHub.media.loading')}
      </div>
    )
  }

  return <img src={blobUrl} alt={alt} loading="lazy" style={style} />
}

export interface MediaAssetLibraryProps {
  defaultKind?: 'all' | 'image' | 'video'
  lockKind?: boolean
  defaultSource?: string
  sourcePlatform?: string
  uploadSource?: string
  selectable?: boolean
  multiple?: boolean
  maxSelect?: number
  onConfirmSelect?: (items: MediaAssetItem[]) => void
  onCancelSelect?: () => void
  compact?: boolean
  refreshNonce?: number
}

export default function MediaAssetLibrary(props: MediaAssetLibraryProps) {
  useLang()
  const categoryMeta = getCategoryMeta()
  const sourceLabels = getSourceLabels()
  const sourceFilterOptions = getSourceFilterOptions()
  const {
    defaultKind = 'all',
    lockKind = false,
    defaultSource = '',
    sourcePlatform = 'global',
    uploadSource = 'manual',
    selectable = false,
    multiple = true,
    maxSelect = 18,
    onConfirmSelect,
    onCancelSelect,
    compact = false,
    refreshNonce = 0,
  } = props

  const { enqueueUploads, activeCount, setTrayOpen, setTrayMinimized } = useMediaUpload()
  const [kindFilter, setKindFilter] = useState<'all' | 'image' | 'video'>(defaultKind)
  const [categoryFilter, setCategoryFilter] = useState<'all' | 'ai' | 'recording' | 'manual'>('all')
  const [sourceFilter, setSourceFilter] = useState(defaultSource)
  const [keyword, setKeyword] = useState('')
  const [items, setItems] = useState<MediaAssetItem[]>([])
  const [stats, setStats] = useState<MediaAssetStats>({ total: 0, images: 0, videos: 0, total_bytes: 0 })
  const [loading, setLoading] = useState(false)
  const [dragOver, setDragOver] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [selectedIds, setSelectedIds] = useState<string[]>([])

  // 预览与编辑弹窗
  const [previewItem, setPreviewItem] = useState<MediaAssetItem | null>(null)
  const [editItem, setEditItem] = useState<MediaAssetItem | null>(null)
  const [editTitle, setEditTitle] = useState('')
  const [editTags, setEditTags] = useState('')
  const [editBusy, setEditBusy] = useState(false)

  const fileInputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    setKindFilter(defaultKind)
  }, [defaultKind])

  const loadAssets = useCallback(async () => {
    setLoading(true)
    setErr(null)
    try {
      const r = await api.get<{ ok: boolean; items?: MediaAssetItem[]; stats?: MediaAssetStats }>(
        '/api/media_assets',
        {
          kind: kindFilter === 'all' ? '' : kindFilter,
          category: categoryFilter === 'all' ? '' : categoryFilter,
          source: sourceFilter,
          q: keyword.trim(),
          limit: 120,
        },
        30000,
      )
      setItems(Array.isArray(r.items) ? r.items : [])
      if (r.stats) setStats(r.stats)
    } catch (e) {
      setErr(toErr(e, t('pubHub.media.loadLibFailed')))
    } finally {
      setLoading(false)
    }
  }, [kindFilter, categoryFilter, sourceFilter, keyword])

  useEffect(() => {
    void loadAssets()
  }, [loadAssets, refreshNonce])

  // 监听全局后台上传完成/去重事件，自动同步刷新素材列表（跨页面后台上传完成也能实时看到）
  useEffect(() => {
    const onChanged = () => {
      void loadAssets()
    }
    window.addEventListener(MEDIA_ASSETS_CHANGED_EVENT, onChanged)
    return () => window.removeEventListener(MEDIA_ASSETS_CHANGED_EVENT, onChanged)
  }, [loadAssets])

  const submitFilesToBackground = useCallback(
    (pickedFiles: File[]) => {
      if (!pickedFiles.length) return
      setErr(null)
      enqueueUploads(pickedFiles, {
        source: uploadSource,
        sourcePlatform,
        restrictKind: lockKind && defaultKind !== 'all' ? defaultKind : undefined,
        onAssetReady: (asset) => {
          void loadAssets()
          if (selectable) {
            if (lockKind && defaultKind !== 'all' && asset.kind !== defaultKind) return
            setSelectedIds((prev) => {
              const next = multiple ? [...prev] : []
              if (!next.includes(asset.id) && next.length < maxSelect) next.push(asset.id)
              return next
            })
          }
        },
      })
    },
    [enqueueUploads, uploadSource, sourcePlatform, lockKind, defaultKind, loadAssets, selectable, multiple, maxSelect],
  )

  const handleUploadFiles = (e: ChangeEvent<HTMLInputElement>) => {
    // 必须先拷贝 FileList 再清空 input.value；直接先清空 value 会把实时 FileList 置空导致上传无反应！
    const pickedFiles = Array.from(e.target.files || [])
    e.target.value = ''
    submitFilesToBackground(pickedFiles)
  }

  const handleDropFiles = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setDragOver(false)
    const dropped = Array.from(e.dataTransfer?.files || [])
    submitFilesToBackground(dropped)
  }

  const toggleSelect = (item: MediaAssetItem) => {
    if (!selectable) return
    if (lockKind && defaultKind !== 'all' && item.kind !== defaultKind) {
      toast.warn(t('pubHub.media.onlyKindAllowed', { kind: defaultKind === 'video' ? t('pubHub.media.kindVideo') : t('pubHub.media.kindImage') }))
      return
    }
    setSelectedIds((prev) => {
      if (prev.includes(item.id)) {
        return prev.filter((id) => id !== item.id)
      }
      if (!multiple) return [item.id]
      if (prev.length >= maxSelect) {
        toast.warn(t('pubHub.media.maxSelect', { max: maxSelect }))
        return prev
      }
      return [...prev, item.id]
    })
  }

  const handleDelete = async (item: MediaAssetItem) => {
    try {
      await api.del(`/api/media_assets/${encodeURIComponent(item.id)}`)
      setItems((prev) => prev.filter((x) => x.id !== item.id))
      setSelectedIds((prev) => prev.filter((id) => id !== item.id))
      toast.success(t('pubHub.media.deleted', { name: item.title || item.id }))
      void loadAssets()
    } catch (e) {
      setErr(toErr(e, t('pubHub.media.deleteFailed')))
    }
  }

  const openEdit = (item: MediaAssetItem) => {
    setEditItem(item)
    setEditTitle(item.title || '')
    setEditTags((item.tags || []).join(', '))
  }

  const handleSaveEdit = async () => {
    if (!editItem) return
    setEditBusy(true)
    try {
      const tags = editTags
        .split(/[,，\s]+/)
        .map((s) => s.trim().replace(/^#+/, ''))
        .filter(Boolean)
      const r = await api.patch<{ ok: boolean; item?: MediaAssetItem }>(
        `/api/media_assets/${encodeURIComponent(editItem.id)}`,
        { title: editTitle.trim(), tags },
      )
      if (r.item) {
        setItems((prev) => prev.map((x) => (x.id === editItem.id ? r.item! : x)))
      }
      setEditItem(null)
      toast.success(t('pubHub.media.updated'))
    } catch (e) {
      setErr(toErr(e, t('pubHub.media.updateFailed')))
    } finally {
      setEditBusy(false)
    }
  }

  const handleDownload = async (item: MediaAssetItem) => {
    const filename = item.file_name || `${item.title || item.id}.${item.kind === 'video' ? 'mp4' : 'png'}`
    // 优先通过签名直链流式下载（尤其大视频绝不拉入浏览器 RAM）
    if (item.signed_url) {
      const a = document.createElement('a')
      a.href = item.signed_url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      return
    }
    try {
      const resp = await fetch(item.url, { headers: buildMediaAuthHeaders(), credentials: 'same-origin' })
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      const blob = await resp.blob()
      const u = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = u
      a.download = filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      window.setTimeout(() => URL.revokeObjectURL(u), 2000)
    } catch (e) {
      toast.warn(t('pubHub.media.downloadFailed', { msg: e instanceof Error ? e.message : t('pubHub.media.unknownErr') }))
    }
  }

  const handleConfirm = () => {
    const byId = new Map(items.map((x) => [x.id, x]))
    const picked = selectedIds.map((id) => byId.get(id)).filter((x): x is MediaAssetItem => Boolean(x))
    if (picked.length === 0) {
      toast.warn(t('pubHub.media.pickAtLeastOne'))
      return
    }
    onConfirmSelect?.(picked)
  }

  const acceptAttr =
    lockKind && defaultKind === 'image'
      ? 'image/png,image/jpeg,image/webp,image/gif'
      : lockKind && defaultKind === 'video'
        ? 'video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm'
        : 'image/png,image/jpeg,image/webp,image/gif,video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm'

  const content = (
    <Stack gap={12}>
      {!compact && (
        <StatRow>
          <StatTile label={t('pubHub.media.statTotal')} value={String(stats.total)} />
          <StatTile label={t('pubHub.media.statImages')} value={String(stats.images)} />
          <StatTile label={t('pubHub.media.statVideos')} value={String(stats.videos)} />
          <StatTile label={t('pubHub.media.statBytes')} value={fmtBytes(stats.total_bytes)} />
        </StatRow>
      )}

      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      {/* 分类存储页签：AI 素材 / 录像素材 / 手动上传 */}
      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', paddingBottom: 2 }}>
        {(['all', 'ai', 'recording', 'manual'] as const).map((c) => {
          const cnt =
            c === 'all'
              ? stats.total
              : c === 'ai'
                ? (stats.by_category?.ai ?? 0)
                : c === 'recording'
                  ? (stats.by_category?.recording ?? 0)
                  : (stats.by_category?.manual ?? 0)
          const lbl = c === 'all' ? t('pubHub.media.allCats') : categoryMeta[c].label
          return (
            <Button
              key={c}
              size="sm"
              kind={categoryFilter === c ? 'primary' : 'ghost'}
              onClick={() => setCategoryFilter(c)}
            >
              {lbl} ({cnt})
            </Button>
          )
        })}
      </div>

      {/* 顶部筛选与上传工具栏 */}
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between' }}>
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          {!lockKind && (
            <>
              {(['all', 'image', 'video'] as const).map((k) => (
                <Button
                  key={k}
                  size="sm"
                  kind={kindFilter === k ? 'primary' : 'ghost'}
                  onClick={() => setKindFilter(k)}
                >
                  {k === 'all' ? t('pubHub.media.tabAll', { n: stats.total }) : k === 'image' ? t('pubHub.media.tabImg', { n: stats.images }) : t('pubHub.media.tabVid', { n: stats.videos })}
                </Button>
              ))}
            </>
          )}
          <div style={{ minWidth: 145 }}>
            <Select value={sourceFilter} onChange={setSourceFilter} options={sourceFilterOptions} />
          </div>
          <div style={{ minWidth: 165 }}>
            <Input value={keyword} onChange={setKeyword} placeholder={t('pubHub.media.searchPh')} />
          </div>
        </div>

        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept={acceptAttr}
            style={{ display: 'none' }}
            onChange={handleUploadFiles}
          />
          <Button size="sm" kind="primary" onClick={() => fileInputRef.current?.click()}>
            {t('pubHub.media.uploadBtn', { kind: lockKind && defaultKind === 'image' ? t('pubHub.media.kindImage') : lockKind && defaultKind === 'video' ? t('pubHub.media.kindVideo') : t('pubHub.media.kindBoth') })}
          </Button>
          {activeCount > 0 && (
            <Button
              size="sm"
              kind="ghost"
              onClick={() => {
                setTrayOpen(true)
                setTrayMinimized(false)
              }}
            >
              {t('pubHub.gen.bgUploading', { n: activeCount })}
            </Button>
          )}
          <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadAssets()}>
            {t('pubHub.media.refresh')}
          </Button>
        </div>
      </div>

      {/* 拖拽异步上传提示条（支持多选拖拽、后台异步传输与自动 SHA-256 去重） */}
      <div
        onDragOver={(e) => {
          e.preventDefault()
          if (!dragOver) setDragOver(true)
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={handleDropFiles}
        onClick={() => fileInputRef.current?.click()}
        style={{
          cursor: 'pointer',
          padding: '10px 14px',
          borderRadius: 10,
          border: dragOver ? '1.5px dashed var(--accent, #6366f1)' : '1px dashed var(--line)',
          background: dragOver ? 'color-mix(in srgb, var(--accent, #6366f1) 10%, var(--bg2))' : 'var(--bg2)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          flexWrap: 'wrap',
          fontSize: 12,
          color: 'var(--fg2)',
          transition: 'all 0.15s ease',
        }}
      >
        <span>
          {t('pubHub.media.dropPrefix', { kind: lockKind && defaultKind === 'image' ? t('pubHub.media.kindImage') : lockKind && defaultKind === 'video' ? t('pubHub.media.kindVideo') : t('pubHub.media.kindBoth') })}<strong>{t('pubHub.media.dropAsync')}</strong>{t('pubHub.media.dropMid')}<strong>{t('pubHub.media.dropDedup')}</strong>
        </span>
        <Badge tone="info">{t('pubHub.media.sizeLimit')}</Badge>
      </div>

      {/* 网格展示 */}
      {items.length === 0 ? (
        <Empty
          label={loading ? t('pubHub.media.loadingLib') : t('pubHub.media.emptyLib')}
          hint={t('pubHub.media.emptyHint')}
        />
      ) : (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: compact ? 'repeat(auto-fill, minmax(150px, 1fr))' : 'repeat(auto-fill, minmax(195px, 1fr))',
            gap: 12,
          }}
        >
          {items.map((item) => {
            const selIdx = selectedIds.indexOf(item.id)
            const isSel = selIdx >= 0
            return (
              <div
                key={item.id}
                onClick={selectable ? () => toggleSelect(item) : undefined}
                style={{
                  borderRadius: 12,
                  overflow: 'hidden',
                  border: isSel ? '2px solid var(--accent, #2563eb)' : '1px solid var(--line)',
                  background: 'var(--bg2)',
                  cursor: selectable ? 'pointer' : 'default',
                  display: 'flex',
                  flexDirection: 'column',
                  position: 'relative',
                  transition: 'border-color 0.15s',
                }}
              >
                {/* 媒体缩略图 */}
                <div style={{ position: 'relative', aspectRatio: '4 / 3', background: '#0f172a', overflow: 'hidden' }}>
                  <MediaAuthPreview
                    kind={item.kind}
                    src={item.url}
                    signedUrl={item.signed_url}
                    posterUrl={item.poster_url}
                    alt={item.title}
                    style={{
                      width: '100%',
                      height: '100%',
                      objectFit: item.kind === 'video' ? 'contain' : 'cover',
                      display: 'block',
                    }}
                  />
                  <div
                    style={{
                      position: 'absolute',
                      top: 6,
                      left: 6,
                      display: 'flex',
                      gap: 4,
                      flexWrap: 'wrap',
                    }}
                  >
                    <Badge tone={item.kind === 'video' ? 'info' : 'neutral'}>
                      {item.kind === 'video' ? t('pubHub.media.badgeVideo') : t('pubHub.media.badgeImage')}
                    </Badge>
                    <Badge tone="neutral">{sourceLabels[item.source] || item.source}</Badge>
                  </div>
                  {selectable && isSel && (
                    <div
                      style={{
                        position: 'absolute',
                        top: 6,
                        right: 6,
                        background: 'var(--accent, #2563eb)',
                        color: '#fff',
                        fontWeight: 700,
                        fontSize: 12,
                        borderRadius: 999,
                        padding: '2px 8px',
                      }}
                    >
                      ✓ #{selIdx + 1}
                    </div>
                  )}
                </div>

                {/* 元信息与操作 */}
                <div style={{ padding: '8px 10px', display: 'flex', flexDirection: 'column', gap: 5, flex: 1 }}>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 5,
                    }}
                  >
                    {item.category && categoryMeta[item.category] && (
                      <span
                        style={{
                          fontSize: 10,
                          padding: '1px 5px',
                          borderRadius: 6,
                          background: 'var(--bg3)',
                          color: 'var(--fg2)',
                          flexShrink: 0,
                        }}
                      >
                        {categoryMeta[item.category].badge}
                      </span>
                    )}
                    <div
                      style={{
                        fontWeight: 600,
                        fontSize: 12.5,
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                      title={item.title}
                    >
                      {item.title || item.id}
                    </div>
                  </div>
                  <div className="muted" style={{ fontSize: 11, display: 'flex', justifyContent: 'space-between', gap: 4 }}>
                    <span>
                      {fmtBytes(item.size_bytes)}
                      {item.width && item.height ? ` · ${item.width}×${item.height}` : ''}
                    </span>
                    <span>{fmtTime(item.created_at).slice(5, 16)}</span>
                  </div>
                  {item.tags && item.tags.length > 0 && (
                    <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                      {item.tags.slice(0, 3).map((t) => (
                        <span
                          key={t}
                          style={{
                            fontSize: 10.5,
                            padding: '1px 6px',
                            borderRadius: 999,
                            background: 'var(--bg3)',
                            color: 'var(--fg2)',
                          }}
                        >
                          #{t}
                        </span>
                      ))}
                    </div>
                  )}
                  <div
                    className="hstack"
                    style={{ gap: 4, marginTop: 'auto', paddingTop: 4 }}
                    onClick={(e) => e.stopPropagation()}
                  >
                    <Button size="sm" kind="ghost" onClick={() => setPreviewItem(item)}>
                      {t('pubHub.media.preview')}
                    </Button>
                    {!selectable && (
                      <>
                        <Button size="sm" kind="ghost" onClick={() => openEdit(item)}>
                          {t('pubHub.media.edit')}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => void handleDelete(item)}>
                          {t('pubHub.media.delete')}
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* 选择器底部确认条 */}
      {selectable && (
        <div
          className="hstack"
          style={{
            justifyContent: 'space-between',
            paddingTop: 10,
            borderTop: '1px solid var(--line)',
            flexWrap: 'wrap',
            gap: 8,
          }}
        >
          <span style={{ fontSize: 12.5, color: 'var(--fg2)' }}>
            {t('pubHub.media.selectedPrefix')}<strong>{selectedIds.length}</strong> / {multiple ? maxSelect : 1}{t('pubHub.media.selectedSuffix')}
            {selectedIds.length > 0 && (
              <button
                type="button"
                onClick={() => setSelectedIds([])}
                style={{
                  marginLeft: 8,
                  border: 'none',
                  background: 'none',
                  color: 'var(--fg3)',
                  cursor: 'pointer',
                  fontSize: 12,
                }}
              >
                {t('pubHub.media.clearSel')}
              </button>
            )}
          </span>
          <div className="hstack" style={{ gap: 8 }}>
            {onCancelSelect && (
              <Button size="sm" kind="ghost" onClick={onCancelSelect}>
                {t('pubHub.cover.cancel')}
              </Button>
            )}
            <Button size="sm" kind="primary" disabled={selectedIds.length === 0} onClick={handleConfirm}>
              {t('pubHub.media.confirmPick', { n: selectedIds.length })}
            </Button>
          </div>
        </div>
      )}

      {/* 大图 / 视频播放预览弹窗 */}
      <Modal
        open={Boolean(previewItem)}
        title={previewItem ? `${previewItem.kind === 'video' ? '🎬' : '🖼'} ${previewItem.title || previewItem.id}` : ''}
        onClose={() => setPreviewItem(null)}
        width={760}
      >
        {previewItem && (
          <Stack gap={10}>
            <div
              style={{
                borderRadius: 10,
                overflow: 'hidden',
                background: '#000',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              <MediaAuthPreview
                kind={previewItem.kind}
                src={previewItem.url}
                signedUrl={previewItem.signed_url}
                posterUrl={previewItem.poster_url}
                alt={previewItem.title}
                controls
                style={{
                  width: 'auto',
                  height: 'auto',
                  maxWidth: '100%',
                  maxHeight: '72vh',
                  objectFit: 'contain',
                  margin: '0 auto',
                  display: 'block',
                }}
              />
            </div>
            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12.5 }}>
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                <Badge tone={previewItem.kind === 'video' ? 'info' : 'neutral'}>
                  {previewItem.kind === 'video' ? t('pubHub.media.kindVideo') : t('pubHub.media.kindImage')}
                </Badge>
                <Badge tone="neutral">{sourceLabels[previewItem.source] || previewItem.source}</Badge>
                <span className="muted">
                  {fmtBytes(previewItem.size_bytes)}
                  {previewItem.width && previewItem.height ? ` · ${previewItem.width}×${previewItem.height}` : ''}
                </span>
              </div>
              <Button size="sm" kind="primary" onClick={() => void handleDownload(previewItem)}>
                {t('pubHub.media.downloadLocal')}
              </Button>
            </div>
            {previewItem.prompt && (
              <div
                style={{
                  padding: '8px 10px',
                  borderRadius: 8,
                  background: 'var(--bg2)',
                  fontSize: 12,
                  color: 'var(--fg2)',
                }}
              >
                <strong>{t('pubHub.media.promptLabel')}</strong>
                {previewItem.prompt}
              </div>
            )}
          </Stack>
        )}
      </Modal>

      {/* 重命名 / 标签编辑弹窗 */}
      <Modal
        open={Boolean(editItem)}
        title={t('pubHub.media.editModalTitle')}
        onClose={() => setEditItem(null)}
        width={460}
      >
        <Stack gap={10}>
          <Field label={t('pubHub.media.nameLabel')}>
            <Input value={editTitle} onChange={setEditTitle} placeholder={t('pubHub.media.namePh')} />
          </Field>
          <Field label={t('pubHub.media.tagsLabel')}>
            <Input value={editTags} onChange={setEditTags} placeholder={t('pubHub.media.tagsPh')} />
          </Field>
          <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8 }}>
            <Button size="sm" kind="ghost" onClick={() => setEditItem(null)}>
              {t('pubHub.cover.cancel')}
            </Button>
            <Button size="sm" kind="primary" busy={editBusy} onClick={() => void handleSaveEdit()}>
              {t('pubHub.media.saveEdit')}
            </Button>
          </div>
        </Stack>
      </Modal>
    </Stack>
  )

  if (compact) return content
  return (
    <Card
      title={t('pubHub.media.cardTitle')}
      subtitle={t('pubHub.media.cardSubtitle')}
    >
      {content}
    </Card>
  )
}

/** 跨平台通用的「从素材库选取图片/视频」弹窗组件。 */
export function MediaAssetPickerModal(props: {
  open: boolean
  acceptKind?: 'all' | 'image' | 'video'
  multiple?: boolean
  maxSelect?: number
  title?: string
  sourcePlatform?: string
  uploadSource?: string
  onClose: () => void
  onSelect: (items: MediaAssetItem[]) => void
}) {
  useLang()
  const {
    open,
    acceptKind = 'all',
    multiple = true,
    maxSelect = 18,
    title,
    sourcePlatform = 'global',
    uploadSource = 'manual',
    onClose,
    onSelect,
  } = props

  const modalTitle =
    title ||
    (acceptKind === 'image'
      ? t('pubHub.media.pickImages')
      : acceptKind === 'video'
        ? t('pubHub.media.pickVideos')
        : t('pubHub.media.pickAny'))

  return (
    <Modal open={open} title={modalTitle} onClose={onClose} width={920}>
      {open && (
        <MediaAssetLibrary
          compact
          selectable
          defaultKind={acceptKind}
          lockKind={acceptKind !== 'all'}
          multiple={multiple}
          maxSelect={maxSelect}
          sourcePlatform={sourcePlatform}
          uploadSource={uploadSource}
          onCancelSelect={onClose}
          onConfirmSelect={(picked) => {
            onSelect(picked)
            onClose()
          }}
        />
      )}
    </Modal>
  )
}
