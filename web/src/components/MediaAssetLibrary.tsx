// 全平台统一媒体素材库组件（支持图片与最高 200MB 视频，按登录账号严格隔离）。
//
// 一次入库、全平台共用：
//   - 小红书工作台内置「📦 素材库」页签 + 「📦 从素材库选图」选择器；
//   - Muse 反代工作台内置「📦 素材库」页签 + 生图/生视频结果一键/自动入库；
//   - 抖音发布工作台（视频 / 图文 / 日常）及后续 B站/快手/视频号均直接从本素材库拉取素材。

import { useCallback, useEffect, useRef, useState } from 'react'
import type { ChangeEvent, CSSProperties, DragEvent } from 'react'
import { ApiError, api, getConsoleToken } from '../api'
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
}

const SOURCE_LABELS: Record<string, string> = {
  muse_image: 'Muse 生图',
  muse_video: 'Muse 生视频',
  xhs_upload: '小红书上传',
  xhs_ai: '小红书 AI 图',
  xhs_cover: '小红书封面',
  douyin_upload: '抖音上传',
  manual: '本地上传',
}

const SOURCE_FILTER_OPTIONS = [
  { value: '', label: '全部来源' },
  { value: 'muse_image', label: '🎨 Muse 生图' },
  { value: 'muse_video', label: '🎬 Muse 生视频' },
  { value: 'xhs_upload', label: '📕 小红书上传' },
  { value: 'xhs_ai', label: '✨ 小红书 AI 配图' },
  { value: 'xhs_cover', label: '🖼 小红书封面' },
  { value: 'douyin_upload', label: '🎵 抖音上传' },
  { value: 'manual', label: '📤 手动上传' },
]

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

/** 通用本地图片/视频上传助手：全量走 Multipart 二进制直传（最高 200MB）并自动在服务端执行 SHA-256 去重。 */
export async function uploadLocalMediaFiles(
  files: File[],
  opts?: {
    source?: string
    sourcePlatform?: string
    tags?: string[]
  },
): Promise<MediaAssetItem[]> {
  const saved: MediaAssetItem[] = []
  const src = opts?.source || 'manual'
  const plat = opts?.sourcePlatform || 'global'
  const tags = opts?.tags || []

  for (const f of files) {
    const isVideo = f.type.startsWith('video/') || /\.(mp4|mov|m4v|webm|mkv)$/i.test(f.name)
    if (isVideo && f.size > 200 * 1024 * 1024) {
      throw new Error(`视频「${f.name}」超过 200MB 上限`)
    }
    if (!isVideo && f.size > 20 * 1024 * 1024) {
      throw new Error(`图片「${f.name}」超过 20MB 上限`)
    }

    const fd = new FormData()
    fd.append('file', f)
    fd.append('title', f.name.replace(/\.[^.]+$/, ''))
    fd.append('tags', tags.join(','))
    fd.append('source', src)
    fd.append('source_platform', plat)
    const resp = await fetch('/api/media_assets/upload_raw', {
      method: 'POST',
      headers: buildMediaAuthHeaders(),
      body: fd,
      credentials: 'same-origin',
    })
    const js = await resp.json().catch(() => ({}))
    if (!resp.ok || !js?.item) {
      throw new Error(typeof js?.detail === 'string' ? js.detail : `上传 ${f.name} 失败 (HTTP ${resp.status})`)
    }
    saved.push(js.item as MediaAssetItem)
  }
  return saved
}

/** 租户隔离媒体预览组件：统一通过 Header 鉴权加载图片或视频 Blob URL，绝不在 URL 泄露 Token。 */
export function MediaAuthPreview(props: {
  kind: 'image' | 'video' | string
  src: string
  alt?: string
  controls?: boolean
  style?: CSSProperties
}) {
  const { kind, src, alt = '媒体素材', controls = false, style } = props
  const [blobUrl, setBlobUrl] = useState('')
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let active = true
    let created = ''
    setFailed(false)
    setBlobUrl('')
    if (!src) return () => {}
    if (src.startsWith('data:') || src.startsWith('blob:')) {
      setBlobUrl(src)
      return () => {}
    }

    fetch(src, {
      method: 'GET',
      headers: buildMediaAuthHeaders(),
      credentials: 'same-origin',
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
      .catch(() => {
        if (active) setFailed(true)
      })

    return () => {
      active = false
      if (created) URL.revokeObjectURL(created)
    }
  }, [src])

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
        加载失败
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
        加载中…
      </div>
    )
  }

  if (kind === 'video') {
    return (
      <video
        src={blobUrl}
        controls={controls}
        muted={!controls}
        playsInline
        preload="metadata"
        style={{ background: '#000', ...style }}
      />
    )
  }
  return <img src={blobUrl} alt={alt} style={style} />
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
          source: sourceFilter,
          q: keyword.trim(),
          limit: 120,
        },
        30000,
      )
      setItems(Array.isArray(r.items) ? r.items : [])
      if (r.stats) setStats(r.stats)
    } catch (e) {
      setErr(toErr(e, '加载统一素材库失败'))
    } finally {
      setLoading(false)
    }
  }, [kindFilter, sourceFilter, keyword])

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
      toast.warn(`当前仅允许选择${defaultKind === 'video' ? '视频' : '图片'}素材`)
      return
    }
    setSelectedIds((prev) => {
      if (prev.includes(item.id)) {
        return prev.filter((id) => id !== item.id)
      }
      if (!multiple) return [item.id]
      if (prev.length >= maxSelect) {
        toast.warn(`最多选择 ${maxSelect} 个素材`)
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
      toast.success(`已删除素材「${item.title || item.id}」`)
      void loadAssets()
    } catch (e) {
      setErr(toErr(e, '删除素材失败'))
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
      toast.success('素材信息已更新')
    } catch (e) {
      setErr(toErr(e, '更新素材信息失败'))
    } finally {
      setEditBusy(false)
    }
  }

  const handleDownload = async (item: MediaAssetItem) => {
    try {
      const resp = await fetch(item.url, { headers: buildMediaAuthHeaders(), credentials: 'same-origin' })
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      const blob = await resp.blob()
      const u = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = u
      a.download = item.file_name || `${item.title || item.id}.${item.kind === 'video' ? 'mp4' : 'png'}`
      document.body.appendChild(a)
      a.click()
      a.remove()
      window.setTimeout(() => URL.revokeObjectURL(u), 2000)
    } catch (e) {
      toast.warn(`下载失败：${e instanceof Error ? e.message : '未知错误'}`)
    }
  }

  const handleConfirm = () => {
    const byId = new Map(items.map((x) => [x.id, x]))
    const picked = selectedIds.map((id) => byId.get(id)).filter((x): x is MediaAssetItem => Boolean(x))
    if (picked.length === 0) {
      toast.warn('请先点击选择至少 1 个素材')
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
          <StatTile label="素材总数" value={String(stats.total)} />
          <StatTile label="🖼 图片素材" value={String(stats.images)} />
          <StatTile label="🎬 视频素材" value={String(stats.videos)} />
          <StatTile label="占用空间" value={fmtBytes(stats.total_bytes)} />
        </StatRow>
      )}

      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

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
                  {k === 'all' ? `全部 (${stats.total})` : k === 'image' ? `🖼 图片 (${stats.images})` : `🎬 视频 (${stats.videos})`}
                </Button>
              ))}
            </>
          )}
          <div style={{ minWidth: 145 }}>
            <Select value={sourceFilter} onChange={setSourceFilter} options={SOURCE_FILTER_OPTIONS} />
          </div>
          <div style={{ minWidth: 165 }}>
            <Input value={keyword} onChange={setKeyword} placeholder="搜索标题 / 标签 / 提示词..." />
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
            📤 上传{lockKind && defaultKind === 'image' ? '图片' : lockKind && defaultKind === 'video' ? '视频' : '图片 / 视频'}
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
              ⏳ 后台上传中 ({activeCount})
            </Button>
          )}
          <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadAssets()}>
            刷新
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
          📥 点击或将本地{lockKind && defaultKind === 'image' ? '图片' : lockKind && defaultKind === 'video' ? '视频' : '图片 / 视频'}拖拽到此处 — 支持<strong>后台异步上传</strong>（切页不中断）与 <strong>SHA-256 自动防重秒传</strong>
        </span>
        <Badge tone="info">图片 ≤20MB · 视频 ≤200MB</Badge>
      </div>

      {/* 网格展示 */}
      {items.length === 0 ? (
        <Empty
          label={loading ? '正在加载素材库…' : '素材库暂无匹配内容'}
          hint="支持上传本地图片（≤20MB）与视频（≤200MB），或从 Muse 反代、小红书 AI 配图 / 封面工坊自动归档入库，全平台共用。"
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
                    alt={item.title}
                    style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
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
                      {item.kind === 'video' ? '🎬 视频' : '🖼 图片'}
                    </Badge>
                    <Badge tone="neutral">{SOURCE_LABELS[item.source] || item.source}</Badge>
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
                      预览
                    </Button>
                    {!selectable && (
                      <>
                        <Button size="sm" kind="ghost" onClick={() => openEdit(item)}>
                          编辑
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => void handleDelete(item)}>
                          删除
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
            已选 <strong>{selectedIds.length}</strong> / {multiple ? maxSelect : 1} 个素材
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
                清空选择
              </button>
            )}
          </span>
          <div className="hstack" style={{ gap: 8 }}>
            {onCancelSelect && (
              <Button size="sm" kind="ghost" onClick={onCancelSelect}>
                取消
              </Button>
            )}
            <Button size="sm" kind="primary" disabled={selectedIds.length === 0} onClick={handleConfirm}>
              ✓ 确认选用 ({selectedIds.length})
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
            <div style={{ borderRadius: 10, overflow: 'hidden', background: '#000', textAlign: 'center' }}>
              <MediaAuthPreview
                kind={previewItem.kind}
                src={previewItem.url}
                alt={previewItem.title}
                controls
                style={{ maxWidth: '100%', maxHeight: 460, margin: '0 auto', display: 'block' }}
              />
            </div>
            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12.5 }}>
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                <Badge tone={previewItem.kind === 'video' ? 'info' : 'neutral'}>
                  {previewItem.kind === 'video' ? '视频' : '图片'}
                </Badge>
                <Badge tone="neutral">{SOURCE_LABELS[previewItem.source] || previewItem.source}</Badge>
                <span className="muted">
                  {fmtBytes(previewItem.size_bytes)}
                  {previewItem.width && previewItem.height ? ` · ${previewItem.width}×${previewItem.height}` : ''}
                </span>
              </div>
              <Button size="sm" kind="primary" onClick={() => void handleDownload(previewItem)}>
                ⬇ 下载到本地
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
                <strong>生成提示词：</strong>
                {previewItem.prompt}
              </div>
            )}
          </Stack>
        )}
      </Modal>

      {/* 重命名 / 标签编辑弹窗 */}
      <Modal
        open={Boolean(editItem)}
        title="✏️ 编辑素材信息"
        onClose={() => setEditItem(null)}
        width={460}
      >
        <Stack gap={10}>
          <Field label="素材名称">
            <Input value={editTitle} onChange={setEditTitle} placeholder="输入易识别的素材标题..." />
          </Field>
          <Field label="标签（用逗号或空格分隔）">
            <Input value={editTags} onChange={setEditTags} placeholder="如：小红书, 封面, 租房改造" />
          </Field>
          <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8 }}>
            <Button size="sm" kind="ghost" onClick={() => setEditItem(null)}>
              取消
            </Button>
            <Button size="sm" kind="primary" busy={editBusy} onClick={() => void handleSaveEdit()}>
              保存修改
            </Button>
          </div>
        </Stack>
      </Modal>
    </Stack>
  )

  if (compact) return content
  return (
    <Card
      title="📦 全平台统一媒体素材库（图片 & 视频）"
      subtitle="小红书、Muse 反代、抖音及后续所有平台共享同一租户隔离素材库；一次上传或生成，全平台一键调用"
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
      ? '📦 从全平台素材库选取图片'
      : acceptKind === 'video'
        ? '📦 从全平台素材库选取视频'
        : '📦 从全平台素材库选取图片或视频')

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
