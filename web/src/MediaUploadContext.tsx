// 全局异步后台媒体素材上传管理器（支持跨页面/关弹窗持续后台上传、实时进度、并发限流与三层 SHA-256 去重）。
//
// 三层防重复机制：
//   1) 队列与批次内防重：同一文件（name+size+lastModified 或内容 sha256）若已在队列中等待/上传，直接跳过并提示；
//   2) 上传前秒传预检：浏览器计算 SHA-256 后先调用 POST /api/media_assets/check_hash，若素材库已存在同内容文件，
//      0 字节传输秒传复用，绝不重复上传；
//   3) 服务端原子锁去重：即便非 HTTPS 环境跳过客户端哈希或多标签并发，服务端仍按 (owner_id, sha256) 原子判重落盘。

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { api, getConsoleToken } from './api'
import { useAuth } from './AuthContext'
import { t } from './i18n'
import { getDeviceFingerprint } from './lib/fingerprint'
import { toast } from './components/Toast'

export interface MediaAssetItem {
  id: string
  owner_id?: string
  kind: 'image' | 'video' | 'audio' | string
  title: string
  tags: string[]
  source: string
  category?: 'ai' | 'recording' | 'manual' | string
  source_platform: string
  file_name?: string
  mime: string
  size_bytes: number
  width?: number
  height?: number
  duration_s?: number
  prompt?: string
  sha256?: string
  deduplicated?: boolean
  url: string
  signed_url?: string
  poster_url?: string
  created_at: number
}

export type UploadTaskStatus =
  | 'queued'
  | 'hashing'
  | 'uploading'
  | 'deduplicated'
  | 'done'
  | 'error'
  | 'canceled'

export interface MediaUploadTask {
  id: string
  filename: string
  size: number
  kind: 'image' | 'video' | 'audio'
  fingerprint: string
  sha256?: string
  status: UploadTaskStatus
  progress: number
  loadedBytes: number
  speedBps: number
  source: string
  sourcePlatform: string
  tags: string[]
  asset?: MediaAssetItem
  deduplicated?: boolean
  error?: string
  createdAt: number
}

export interface EnqueueUploadOptions {
  source?: string
  sourcePlatform?: string
  tags?: string[]
  /** 仅允许图片、视频或音频时，提前拦截非法类型 */
  restrictKind?: 'image' | 'video' | 'audio'
  /** 每个文件入库完成或命中去重秒传时触发（即使在后台运行也能实时回调） */
  onAssetReady?: (asset: MediaAssetItem, meta: { deduplicated: boolean; taskId: string }) => void
  /** 整批全部结束后触发 */
  onBatchComplete?: (
    items: MediaAssetItem[],
    summary: { uploaded: number; deduplicated: number; failed: number; skipped: number },
  ) => void
}

export interface MediaUploadContextValue {
  tasks: MediaUploadTask[]
  activeCount: number
  trayOpen: boolean
  trayMinimized: boolean
  setTrayOpen: (open: boolean) => void
  setTrayMinimized: (min: boolean) => void
  enqueueUploads: (files: File[], opts?: EnqueueUploadOptions) => string[]
  cancelTask: (taskId: string) => void
  retryTask: (taskId: string) => void
  removeTask: (taskId: string) => void
  clearFinished: () => void
}

export const MEDIA_ASSETS_CHANGED_EVENT = 'media-assets:changed'

const MAX_CONCURRENT = 2
const MAX_IMAGE_BYTES = 20 * 1024 * 1024
const MAX_AUDIO_BYTES = 50 * 1024 * 1024
const MAX_VIDEO_BYTES = 200 * 1024 * 1024
/** 浏览器原生 crypto.subtle 一次读入上限（≤ 100MB 单并发算 SHA-256 零流量秒传；更大文件走服务端流式算哈希去重，避免大视频峰值内存飙升） */
const CLIENT_HASH_MAX_BYTES = 100 * 1024 * 1024

/** 串行化大文件哈希队列，确保同一时刻最多只有 1 个文件调用 file.arrayBuffer()，防止多任务并发 OOM */
let hashQueueTail: Promise<void> = Promise.resolve()

function runWithHashMutex<T>(fn: () => Promise<T>): Promise<T> {
  let release!: () => void
  const prev = hashQueueTail
  hashQueueTail = new Promise<void>((resolve) => {
    release = resolve
  })
  return prev
    .catch(() => {})
    .then(fn)
    .finally(() => release())
}

interface InternalTaskMeta {
  file: File
  batchId: string
  onAssetReady?: EnqueueUploadOptions['onAssetReady']
}

interface BatchTracker {
  expected: number
  finished: number
  uploaded: number
  deduplicated: number
  failed: number
  skipped: number
  assets: MediaAssetItem[]
  onBatchComplete?: EnqueueUploadOptions['onBatchComplete']
}

const MediaUploadContext = createContext<MediaUploadContextValue>({
  tasks: [],
  activeCount: 0,
  trayOpen: false,
  trayMinimized: false,
  setTrayOpen: () => undefined,
  setTrayMinimized: () => undefined,
  enqueueUploads: () => [],
  cancelTask: () => undefined,
  retryTask: () => undefined,
  removeTask: () => undefined,
  clearFinished: () => undefined,
})

function buildUploadAuthHeaders(): Record<string, string> {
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

function detectFileKind(file: File): 'image' | 'video' | 'audio' | null {
  const t = (file.type || '').toLowerCase()
  if (t.startsWith('video/') || /\.(mp4|mov|m4v|webm|mkv)$/i.test(file.name)) return 'video'
  if (t.startsWith('audio/') || /\.(mp3|wav|m4a|aac|ogg|flac)$/i.test(file.name)) return 'audio'
  if (t.startsWith('image/') || /\.(png|jpe?g|webp|gif)$/i.test(file.name)) return 'image'
  return null
}

function fileFingerprint(file: File): string {
  return `${file.name}|${file.size}|${file.lastModified}`
}

async function computeFileSha256(file: File, isCanceled?: () => boolean): Promise<string | null> {
  if (file.size <= 0 || file.size > CLIENT_HASH_MAX_BYTES) return null
  if (typeof window === 'undefined' || !window.crypto || !window.crypto.subtle) return null
  return runWithHashMutex(async () => {
    if (isCanceled?.()) return null
    try {
      const buf = await file.arrayBuffer()
      if (isCanceled?.()) return null
      const digest = await window.crypto.subtle.digest('SHA-256', buf)
      const bytes = new Uint8Array(digest)
      let hex = ''
      for (let i = 0; i < bytes.length; i++) {
        hex += bytes[i].toString(16).padStart(2, '0')
      }
      return hex
    } catch {
      return null
    }
  })
}

function notifyAssetsChanged(asset: MediaAssetItem, deduplicated: boolean) {
  try {
    window.dispatchEvent(
      new CustomEvent(MEDIA_ASSETS_CHANGED_EVENT, {
        detail: { item: asset, deduplicated },
      }),
    )
  } catch {
    /* ignore */
  }
}

export const MediaUploadProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { isAuthenticated, user } = useAuth()
  const [tasks, setTasks] = useState<MediaUploadTask[]>([])
  const [trayOpen, setTrayOpen] = useState(false)
  const [trayMinimized, setTrayMinimized] = useState(false)

  const tasksRef = useRef<MediaUploadTask[]>([])
  tasksRef.current = tasks

  const metaRef = useRef<Map<string, InternalTaskMeta>>(new Map())
  const xhrRef = useRef<Map<string, XMLHttpRequest>>(new Map())
  const batchesRef = useRef<Map<string, BatchTracker>>(new Map())
  const runningIdsRef = useRef<Set<string>>(new Set())
  const activeShaPromisesRef = useRef<Map<string, Promise<MediaAssetItem | null>>>(new Map())
  const seqRef = useRef(0)

  const updateTask = useCallback(
    (taskId: string, patch: Partial<MediaUploadTask>) => {
      setTasks((prev) =>
        prev.map((t) => (t.id === taskId ? { ...t, ...patch } : t)),
      )
    },
    [],
  )

  const settleBatchItem = useCallback(
    (
      batchId: string,
      outcome: 'uploaded' | 'deduplicated' | 'failed' | 'canceled',
      asset?: MediaAssetItem,
    ) => {
      const b = batchesRef.current.get(batchId)
      if (!b) return
      b.finished += 1
      if (outcome === 'uploaded') {
        b.uploaded += 1
        if (asset) b.assets.push(asset)
      } else if (outcome === 'deduplicated') {
        b.deduplicated += 1
        if (asset) b.assets.push(asset)
      } else if (outcome === 'failed') {
        b.failed += 1
      }
      if (b.finished >= b.expected) {
        batchesRef.current.delete(batchId)
        try {
          b.onBatchComplete?.(b.assets, {
            uploaded: b.uploaded,
            deduplicated: b.deduplicated,
            failed: b.failed,
            skipped: b.skipped,
          })
        } catch {
          /* ignore callback errors */
        }
        if (b.uploaded > 0 && b.deduplicated > 0) {
          toast.success(
            t('chrome.upload.batchMixed', { uploaded: b.uploaded, deduplicated: b.deduplicated }),
            { title: t('chrome.upload.libraryUpdatedTitle') },
          )
        } else if (b.uploaded > 0) {
          toast.success(t('chrome.upload.batchUploaded', { count: b.uploaded }), {
            title: t('chrome.upload.uploadDoneTitle'),
          })
        } else if (b.deduplicated > 0 && b.failed === 0) {
          toast.info(
            t('chrome.upload.batchDedupOnly', { count: b.deduplicated }),
            { title: t('chrome.upload.dedupAvoidedTitle') },
          )
        }
      }
    },
    [],
  )

  const runTask = useCallback(
    async (taskId: string) => {
      const task = tasksRef.current.find((t) => t.id === taskId)
      const meta = metaRef.current.get(taskId)
      if (!task || !meta) return
      const { file, batchId, onAssetReady } = meta

      const shaBox: { resolve: ((a: MediaAssetItem | null) => void) | null } = { resolve: null }
      const settleSha = (val: MediaAssetItem | null) => {
        if (shaBox.resolve) {
          const fn = shaBox.resolve
          shaBox.resolve = null
          fn(val)
        }
      }
      let ownedShaKey = ''

      const isTaskCanceled = () => {
        const cur = tasksRef.current.find((t) => t.id === taskId)
        return !cur || cur.status === 'canceled'
      }

      try {
        // 阶段 1：计算 SHA-256 并向后端秒传查重
        updateTask(taskId, { status: 'hashing', progress: 0, error: undefined })
        const sha256 = await computeFileSha256(file, isTaskCanceled)

        // 检查是否已被用户取消
        if (isTaskCanceled()) {
          settleBatchItem(batchId, 'canceled')
          return
        }

        if (sha256) {
          updateTask(taskId, { sha256 })

          // 若同内容（即使不同文件名）正在被另一并发任务上传，直接等待并复用结果，绝不重复上传
          const inflight = activeShaPromisesRef.current.get(sha256)
          if (inflight) {
            const shared = await inflight
            if (isTaskCanceled()) {
              settleBatchItem(batchId, 'canceled')
              return
            }
            if (shared) {
              updateTask(taskId, {
                status: 'deduplicated',
                progress: 100,
                loadedBytes: file.size,
                speedBps: 0,
                asset: shared,
                deduplicated: true,
              })
              try {
                onAssetReady?.(shared, { deduplicated: true, taskId })
              } catch {
                /* ignore */
              }
              notifyAssetsChanged(shared, true)
              settleBatchItem(batchId, 'deduplicated', shared)
              return
            }
          }

          // 注册当前 sha256 的在途 Promise，让并发同内容任务可等待复用
          ownedShaKey = sha256
          const p = new Promise<MediaAssetItem | null>((resolve) => {
            shaBox.resolve = resolve
          })
          activeShaPromisesRef.current.set(sha256, p)

          // 请求后端上传前秒传查重
          try {
            const chk = await api.post<{
              ok?: boolean
              existing?: Record<string, MediaAssetItem>
            }>('/api/media_assets/check_hash', { sha256 }, undefined, 15000)
            const hit = chk?.existing?.[sha256]
            // check_hash 返回后先复核取消态，防止取消竞态误触发 deduplicated 与 onAssetReady
            if (isTaskCanceled()) {
              settleSha(hit && hit.id ? hit : null)
              settleBatchItem(batchId, 'canceled')
              return
            }
            if (hit && hit.id) {
              updateTask(taskId, {
                status: 'deduplicated',
                progress: 100,
                loadedBytes: file.size,
                speedBps: 0,
                asset: hit,
                deduplicated: true,
              })
              settleSha(hit)
              try {
                onAssetReady?.(hit, { deduplicated: true, taskId })
              } catch {
                /* ignore */
              }
              notifyAssetsChanged(hit, true)
              settleBatchItem(batchId, 'deduplicated', hit)
              return
            }
          } catch {
            // 查重预检网络抖动时自动降级到正常上传，由服务端最终 SHA-256 原子锁兜底
          }
        }

        // 再次确认未被取消
        if (isTaskCanceled()) {
          settleSha(null)
          settleBatchItem(batchId, 'canceled')
          return
        }

        // 阶段 2：二进制 FormData + XHR 异步后台直传（实时进度与速率 + 支持取消）
        updateTask(taskId, { status: 'uploading', progress: 1, loadedBytes: 0, speedBps: 0 })

        const result = await new Promise<{ item: MediaAssetItem; deduplicated: boolean }>(
          (resolve, reject) => {
            const xhr = new XMLHttpRequest()
            xhrRef.current.set(taskId, xhr)
            const fd = new FormData()
            fd.append('file', file)
            fd.append('title', file.name.replace(/\.[^.]+$/, ''))
            fd.append('tags', (task.tags || []).join(','))
            fd.append('source', task.source || 'manual')
            fd.append('source_platform', task.sourcePlatform || 'global')

            xhr.open('POST', '/api/media_assets/upload_raw', true)
            xhr.withCredentials = true
            const headers = buildUploadAuthHeaders()
            Object.entries(headers).forEach(([k, v]) => {
              xhr.setRequestHeader(k, v)
            })

            let lastTime = Date.now()
            let lastLoaded = 0

            xhr.upload.onprogress = (ev) => {
              if (!ev.lengthComputable) return
              const now = Date.now()
              const dt = Math.max(1, now - lastTime)
              const delta = Math.max(0, ev.loaded - lastLoaded)
              const speedBps = dt >= 150 ? Math.round((delta * 1000) / dt) : 0
              if (dt >= 150) {
                lastTime = now
                lastLoaded = ev.loaded
              }
              const pct = Math.min(99, Math.max(1, Math.round((ev.loaded / ev.total) * 100)))
              updateTask(taskId, {
                status: 'uploading',
                progress: pct,
                loadedBytes: ev.loaded,
                ...(speedBps > 0 ? { speedBps } : {}),
              })
            }

            xhr.onload = () => {
              xhrRef.current.delete(taskId)
              let js: Record<string, unknown> = {}
              try {
                js = JSON.parse(xhr.responseText || '{}') as Record<string, unknown>
              } catch {
                js = {}
              }
              if (xhr.status >= 200 && xhr.status < 300 && js.item) {
                resolve({
                  item: js.item as MediaAssetItem,
                  deduplicated: Boolean(js.deduplicated || (js.item as MediaAssetItem).deduplicated),
                })
              } else {
                const detail =
                  typeof js.detail === 'string' && js.detail
                    ? js.detail
                    : t('chrome.upload.httpFailed', { name: file.name, status: xhr.status || 0 })
                reject(new Error(detail))
              }
            }

            xhr.onerror = () => {
              xhrRef.current.delete(taskId)
              reject(new Error(t('chrome.upload.networkAborted', { name: file.name })))
            }

            xhr.onabort = () => {
              xhrRef.current.delete(taskId)
              reject(new Error('__CANCELED__'))
            }

            xhr.send(fd)
          },
        )

        const { item, deduplicated } = result
        updateTask(taskId, {
          status: deduplicated ? 'deduplicated' : 'done',
          progress: 100,
          loadedBytes: file.size,
          speedBps: 0,
          asset: item,
          deduplicated,
          sha256: item.sha256 || sha256 || undefined,
        })
        settleSha(item)

        try {
          onAssetReady?.(item, { deduplicated, taskId })
        } catch {
          /* ignore */
        }
        notifyAssetsChanged(item, deduplicated)
        settleBatchItem(batchId, deduplicated ? 'deduplicated' : 'uploaded', item)
      } catch (err) {
        settleSha(null)
        const msg = err instanceof Error ? err.message : t('chrome.upload.genericFailed')
        if (msg === '__CANCELED__') {
          updateTask(taskId, { status: 'canceled', speedBps: 0 })
          settleBatchItem(batchId, 'canceled')
        } else {
          updateTask(taskId, { status: 'error', speedBps: 0, error: msg })
          toast.warn(msg, { title: t('chrome.upload.failedTitle') })
          settleBatchItem(batchId, 'failed')
        }
      } finally {
        if (ownedShaKey) {
          activeShaPromisesRef.current.delete(ownedShaKey)
        }
        runningIdsRef.current.delete(taskId)
      }
    },
    [settleBatchItem, updateTask],
  )

  // 调度器：当 tasks 变化且活跃并发数 < MAX_CONCURRENT 时，自动异步拉起下一批排队任务
  useEffect(() => {
    if (!isAuthenticated) return
    if (runningIdsRef.current.size >= MAX_CONCURRENT) return
    const nextQueued = tasks.filter(
      (t) => t.status === 'queued' && !runningIdsRef.current.has(t.id),
    )
    for (const item of nextQueued) {
      if (runningIdsRef.current.size >= MAX_CONCURRENT) break
      runningIdsRef.current.add(item.id)
      void runTask(item.id)
    }
  }, [tasks, isAuthenticated, runTask])

  // 退出登录或切换租户时：立刻中止所有在途上传并清空队列，确保租户隔离
  useEffect(() => {
    xhrRef.current.forEach((xhr) => {
      try {
        xhr.abort()
      } catch {
        /* ignore */
      }
    })
    xhrRef.current.clear()
    metaRef.current.clear()
    batchesRef.current.clear()
    runningIdsRef.current.clear()
    activeShaPromisesRef.current.clear()
    tasksRef.current = []
    setTasks([])
    setTrayOpen(false)
    setTrayMinimized(false)
  }, [isAuthenticated, user?.id])

  const enqueueUploads = useCallback(
    (files: File[], opts?: EnqueueUploadOptions): string[] => {
      if (!isAuthenticated) {
        toast.warn(t('chrome.upload.loginRequired'))
        return []
      }
      if (!files || files.length === 0) return []

      const source = opts?.source || 'manual'
      const sourcePlatform = opts?.sourcePlatform || 'global'
      const tags = opts?.tags || []
      const restrictKind = opts?.restrictKind

      // 队列中活跃指纹集合（防止重复选中同一文件并发上传）
      const inflightFingerprints = new Set(
        tasksRef.current
          .filter((t) => t.status === 'queued' || t.status === 'hashing' || t.status === 'uploading')
          .map((t) => t.fingerprint),
      )
      const batchFingerprints = new Set<string>()

      const batchId = `batch_${Date.now()}_${++seqRef.current}`
      const newTasks: MediaUploadTask[] = []
      let skippedDup = 0
      const errors: string[] = []

      for (const f of files) {
        const kind = detectFileKind(f)
        if (!kind) {
          errors.push(t('chrome.upload.unsupportedFormat', { name: f.name }))
          continue
        }
        if (restrictKind && kind !== restrictKind) {
          const kindLabel =
            restrictKind === 'video'
              ? t('chrome.upload.kindVideo')
              : restrictKind === 'audio'
                ? t('chrome.upload.kindAudio')
                : t('chrome.upload.kindImage')
          errors.push(t('chrome.upload.kindMismatch', { name: f.name, kind: kindLabel }))
          continue
        }
        if (kind === 'video' && f.size > MAX_VIDEO_BYTES) {
          errors.push(t('chrome.upload.videoTooLarge', { name: f.name }))
          continue
        }
        if (kind === 'audio' && f.size > MAX_AUDIO_BYTES) {
          errors.push(t('chrome.upload.audioTooLarge', { name: f.name }))
          continue
        }
        if (kind === 'image' && f.size > MAX_IMAGE_BYTES) {
          errors.push(t('chrome.upload.imageTooLarge', { name: f.name }))
          continue
        }
        if (f.size <= 0) {
          errors.push(t('chrome.upload.emptyFile', { name: f.name }))
          continue
        }

        const fp = fileFingerprint(f)
        if (inflightFingerprints.has(fp) || batchFingerprints.has(fp)) {
          skippedDup += 1
          continue
        }
        batchFingerprints.add(fp)

        const taskId = `up_${Date.now()}_${++seqRef.current}`
        metaRef.current.set(taskId, {
          file: f,
          batchId,
          onAssetReady: opts?.onAssetReady,
        })
        newTasks.push({
          id: taskId,
          filename: f.name,
          size: f.size,
          kind,
          fingerprint: fp,
          status: 'queued',
          progress: 0,
          loadedBytes: 0,
          speedBps: 0,
          source,
          sourcePlatform,
          tags,
          createdAt: Date.now(),
        })
      }

      if (errors.length > 0) {
        toast.warn(errors.slice(0, 2).join(t('chrome.upload.errorJoiner')), {
          title: t('chrome.upload.partialRejectedTitle'),
        })
      }
      if (skippedDup > 0) {
        toast.info(t('chrome.upload.skippedDup', { count: skippedDup }), {
          title: t('chrome.upload.queueDedupTitle'),
        })
      }

      if (newTasks.length === 0) return []

      batchesRef.current.set(batchId, {
        expected: newTasks.length,
        finished: 0,
        uploaded: 0,
        deduplicated: 0,
        failed: 0,
        skipped: skippedDup,
        assets: [],
        onBatchComplete: opts?.onBatchComplete,
      })

      setTasks((prev) => [...newTasks, ...prev].slice(0, 60))
      setTrayOpen(true)
      setTrayMinimized(false)
      toast.info(
        t('chrome.upload.enqueuedMsg', { count: newTasks.length }),
        { title: t('chrome.upload.enqueuedTitle') },
      )
      return newTasks.map((t) => t.id)
    },
    [isAuthenticated],
  )

  const cancelTask = useCallback(
    (taskId: string) => {
      const xhr = xhrRef.current.get(taskId)
      if (xhr) {
        xhr.abort()
        return
      }
      const task = tasksRef.current.find((t) => t.id === taskId)
      if (task && (task.status === 'queued' || task.status === 'hashing')) {
        updateTask(taskId, { status: 'canceled', speedBps: 0 })
        const meta = metaRef.current.get(taskId)
        if (meta && task.status === 'queued') {
          settleBatchItem(meta.batchId, 'canceled')
        }
      }
    },
    [settleBatchItem, updateTask],
  )

  const retryTask = useCallback(
    (taskId: string) => {
      const meta = metaRef.current.get(taskId)
      if (!meta) {
        toast.warn(t('chrome.upload.retryHandleLost'))
        return
      }
      // 重试归入新单任务批次，避免影响旧批次统计
      const retryBatchId = `retry_${Date.now()}_${++seqRef.current}`
      meta.batchId = retryBatchId
      batchesRef.current.set(retryBatchId, {
        expected: 1,
        finished: 0,
        uploaded: 0,
        deduplicated: 0,
        failed: 0,
        skipped: 0,
        assets: [],
      })
      updateTask(taskId, {
        status: 'queued',
        progress: 0,
        loadedBytes: 0,
        speedBps: 0,
        error: undefined,
      })
    },
    [updateTask],
  )

  const removeTask = useCallback(
    (taskId: string) => {
      cancelTask(taskId)
      metaRef.current.delete(taskId)
      setTasks((prev) => {
        const next = prev.filter((t) => t.id !== taskId)
        if (next.length === 0) setTrayOpen(false)
        return next
      })
    },
    [cancelTask],
  )

  const clearFinished = useCallback(() => {
    setTasks((prev) => {
      const keep = prev.filter(
        (t) => t.status === 'queued' || t.status === 'hashing' || t.status === 'uploading',
      )
      const keepIds = new Set(keep.map((t) => t.id))
      Array.from(metaRef.current.keys()).forEach((k) => {
        if (!keepIds.has(k)) metaRef.current.delete(k)
      })
      if (keep.length === 0) setTrayOpen(false)
      return keep
    })
  }, [])

  const activeCount = useMemo(
    () =>
      tasks.filter(
        (t) => t.status === 'queued' || t.status === 'hashing' || t.status === 'uploading',
      ).length,
    [tasks],
  )

  const value = useMemo<MediaUploadContextValue>(
    () => ({
      tasks,
      activeCount,
      trayOpen,
      trayMinimized,
      setTrayOpen,
      setTrayMinimized,
      enqueueUploads,
      cancelTask,
      retryTask,
      removeTask,
      clearFinished,
    }),
    [
      tasks,
      activeCount,
      trayOpen,
      trayMinimized,
      enqueueUploads,
      cancelTask,
      retryTask,
      removeTask,
      clearFinished,
    ],
  )

  return <MediaUploadContext.Provider value={value}>{children}</MediaUploadContext.Provider>
}

export function useMediaUpload(): MediaUploadContextValue {
  return useContext(MediaUploadContext)
}
