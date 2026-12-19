// 右下角全局悬浮「后台上传管理器」浮窗：
//   - 与 MediaUploadProvider 绑定在应用根节点，切换平台、切换页面或关闭弹窗后上传持续进行；
//   - 实时展示每个文件的哈希查重 / 上传百分比 / 传输速率 / 秒传去重复用 / 失败重试与取消控制；
//   - 可最小化为紧凑胶囊，不遮挡正常创作操作。

import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import { t, useLang } from '../i18n'
import { useMediaUpload, type MediaUploadTask } from '../MediaUploadContext'
import {
  clearFinishedBackgroundTasks,
  removeBackgroundTask,
  useBackgroundTasks,
  type BackgroundTaskItem,
} from '../lib/backgroundTaskStore'
import { Badge, Button } from './ui'

function fmtSize(bytes: number): string {
  const b = Number(bytes) || 0
  if (b < 1024) return `${b} B`
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`
  return `${(b / (1024 * 1024)).toFixed(2)} MB`
}

function fmtSpeed(bps: number): string {
  if (!bps || bps <= 0) return ''
  if (bps < 1024 * 1024) return `${(bps / 1024).toFixed(0)} KB/s`
  return `${(bps / (1024 * 1024)).toFixed(1)} MB/s`
}

function statusMeta(task: MediaUploadTask): {
  label: string
  tone: 'info' | 'ok' | 'warn' | 'bad' | 'neutral'
} {
  switch (task.status) {
    case 'queued':
      return { label: t('chrome.uploadTray.statusQueued'), tone: 'neutral' }
    case 'hashing':
      return { label: t('chrome.uploadTray.statusHashing'), tone: 'info' }
    case 'uploading':
      return { label: t('chrome.uploadTray.statusUploading', { pct: task.progress }), tone: 'info' }
    case 'deduplicated':
      return { label: t('chrome.uploadTray.statusDedup'), tone: 'ok' }
    case 'done':
      return { label: t('chrome.uploadTray.statusDone'), tone: 'ok' }
    case 'error':
      return { label: t('chrome.uploadTray.statusError'), tone: 'bad' }
    case 'canceled':
      return { label: t('chrome.uploadTray.statusCanceled'), tone: 'warn' }
  }
}

function bgKindIcon(kind: BackgroundTaskItem['kind']): string {
  switch (kind) {
    case 'ai_generate':
      return '✨'
    case 'analysis':
      return '📊'
    case 'scrape':
      return '📥'
    default:
      return '⚙️'
  }
}

export default function BackgroundUploadTray() {
  useLang()
  const { user } = useAuth()
  const navigate = useNavigate()
  const {
    tasks,
    activeCount,
    trayOpen,
    trayMinimized,
    setTrayOpen,
    setTrayMinimized,
    cancelTask,
    retryTask,
    removeTask,
    clearFinished,
  } = useMediaUpload()
  const bgTasks = useBackgroundTasks(user?.id)
  const [bgDismissed, setBgDismissed] = useState(false)

  const bgRunningCount = bgTasks.filter((t) => t.status === 'running').length
  const bgDoneCount = bgTasks.filter((t) => t.status === 'done').length
  const bgErrCount = bgTasks.filter((t) => t.status === 'error').length

  useEffect(() => {
    if (bgRunningCount > 0) setBgDismissed(false)
  }, [bgRunningCount])

  const hasUploadVisible = trayOpen && tasks.length > 0
  const hasBgVisible = !bgDismissed && bgTasks.length > 0

  if (!hasUploadVisible && !hasBgVisible) return null

  const totalRunning = activeCount + bgRunningCount
  const doneCount = tasks.filter((t) => t.status === 'done' || t.status === 'deduplicated').length
  const dedupCount = tasks.filter((t) => t.status === 'deduplicated').length
  const errCount = tasks.filter((t) => t.status === 'error').length + bgErrCount
  const totalCount = tasks.length + bgTasks.length
  const totalDone = doneCount + bgDoneCount
  const avgPct =
    tasks.length > 0
      ? Math.round(tasks.reduce((acc, t) => acc + (t.progress || 0), 0) / tasks.length)
      : 0

  const handleClearFinished = () => {
    if (tasks.length > 0) clearFinished()
    if (user?.id) clearFinishedBackgroundTasks(String(user.id))
  }

  const handleCloseTray = () => {
    setTrayOpen(false)
    setBgDismissed(true)
  }

  if (trayMinimized) {
    return (
      <div
        style={{
          position: 'fixed',
          right: 20,
          bottom: 20,
          zIndex: 1200,
          display: 'flex',
          alignItems: 'center',
          gap: 10,
          padding: '9px 14px',
          borderRadius: 999,
          background: 'var(--bg)',
          border: '1px solid var(--accent, #6366f1)',
          boxShadow: '0 10px 28px rgba(0,0,0,0.22)',
          cursor: 'pointer',
          fontSize: 12.5,
          fontWeight: 600,
          color: 'var(--fg)',
        }}
        onClick={() => setTrayMinimized(false)}
        title={t('chrome.uploadTray.expandTitle')}
      >
        <span>{totalRunning > 0 ? '⚡' : errCount > 0 ? '⚠️' : '✅'}</span>
        <span>
          {totalRunning > 0
            ? activeCount > 0
              ? t('chrome.uploadTray.pillRunningWithUpload', { count: totalRunning, pct: avgPct })
              : t('chrome.uploadTray.pillRunning', { count: totalRunning })
            : dedupCount > 0
              ? t('chrome.uploadTray.pillDoneWithDedup', { done: totalDone, total: totalCount, dedup: dedupCount })
              : t('chrome.uploadTray.pillDone', { done: totalDone, total: totalCount })}
        </span>
        <span style={{ fontSize: 11, color: 'var(--accent, #6366f1)' }}>{t('chrome.uploadTray.expandBtn')}</span>
      </div>
    )
  }

  return (
    <div
      style={{
        position: 'fixed',
        right: 20,
        bottom: 20,
        zIndex: 1200,
        width: 396,
        maxWidth: 'calc(100vw - 28px)',
        maxHeight: '64vh',
        display: 'flex',
        flexDirection: 'column',
        borderRadius: 14,
        background: 'var(--bg)',
        border: '1px solid var(--line)',
        boxShadow: '0 16px 40px rgba(0,0,0,0.26)',
        overflow: 'hidden',
      }}
      role="region"
      data-bg-upload-tray="expanded"
      aria-label={t('chrome.uploadTray.regionAria')}
    >
      {/* 顶栏 */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          padding: '10px 14px',
          background: 'var(--bg2)',
          borderBottom: '1px solid var(--line)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
          <strong style={{ fontSize: 13 }}>
            {totalRunning > 0 ? t('chrome.uploadTray.headerRunning') : t('chrome.uploadTray.headerIdle')}
          </strong>
          <Badge tone={totalRunning > 0 ? 'info' : errCount > 0 ? 'warn' : 'ok'}>
            {totalDone}/{totalCount}
          </Badge>
          {dedupCount > 0 && <Badge tone="ok">{t('chrome.uploadTray.dedupBadge', { count: dedupCount })}</Badge>}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          {totalDone + errCount > 0 && (
            <button
              type="button"
              onClick={handleClearFinished}
              style={{
                border: 'none',
                background: 'transparent',
                color: 'var(--fg3)',
                fontSize: 11.5,
                cursor: 'pointer',
                padding: '2px 6px',
              }}
              title={t('chrome.uploadTray.clearFinishedTitle')}
            >
              {t('chrome.uploadTray.clearFinished')}
            </button>
          )}
          <button
            type="button"
            onClick={() => setTrayMinimized(true)}
            style={{
              border: 'none',
              background: 'transparent',
              color: 'var(--fg2)',
              fontSize: 13,
              cursor: 'pointer',
              padding: '2px 6px',
            }}
            title={t('chrome.uploadTray.minimizeTitle')}
          >
            ─
          </button>
          {totalRunning === 0 && (
            <button
              type="button"
              onClick={handleCloseTray}
              style={{
                border: 'none',
                background: 'transparent',
                color: 'var(--fg2)',
                fontSize: 13,
                cursor: 'pointer',
                padding: '2px 6px',
              }}
              title={t('chrome.uploadTray.hideTitle')}
            >
              ✕
            </button>
          )}
        </div>
      </div>

      {/* 后台运行提示条 */}
      {totalRunning > 0 && (
        <div
          style={{
            padding: '5px 14px',
            fontSize: 11.5,
            color: 'var(--fg3)',
            background: 'color-mix(in srgb, var(--accent, #6366f1) 6%, var(--bg))',
            borderBottom: '1px solid var(--line)',
          }}
        >
          {t('chrome.uploadTray.keepAliveNotice')}
        </div>
      )}

      {/* 任务列表 */}
      <div style={{ overflowY: 'auto', padding: '8px 12px', display: 'flex', flexDirection: 'column', gap: 8 }}>
        {bgTasks.map((bt) => {
          const isRunning = bt.status === 'running'
          const tone = bt.status === 'done' ? 'ok' : bt.status === 'error' ? 'bad' : 'info'
          const label =
            bt.status === 'done'
              ? t('chrome.uploadTray.bgDone')
              : bt.status === 'error'
                ? t('chrome.uploadTray.bgError')
                : t('chrome.uploadTray.bgRunning')
          return (
            <div
              key={bt.id}
              style={{
                padding: '8px 10px',
                borderRadius: 10,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
                display: 'flex',
                flexDirection: 'column',
                gap: 5,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <div
                  style={{
                    fontSize: 12.5,
                    fontWeight: 600,
                    color: 'var(--fg)',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                    flex: 1,
                    minWidth: 0,
                  }}
                  title={bt.title}
                >
                  {bgKindIcon(bt.kind)} {bt.title}
                </div>
                <Badge tone={tone}>{label}</Badge>
              </div>
              {bt.detail && (
                <div style={{ fontSize: 11.5, color: bt.status === 'error' ? '#ef4444' : 'var(--fg3)', lineHeight: 1.4 }}>
                  {bt.detail}
                </div>
              )}
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 6 }}>
                {bt.route && (
                  <Button size="sm" kind="ghost" onClick={() => navigate(bt.route!)}>
                    {t('chrome.uploadTray.viewRoute')}
                  </Button>
                )}
                {!isRunning && (
                  <button
                    type="button"
                    onClick={() => removeBackgroundTask(bt.id)}
                    style={{
                      border: 'none',
                      background: 'transparent',
                      color: 'var(--fg3)',
                      cursor: 'pointer',
                      fontSize: 11.5,
                      padding: '1px 4px',
                    }}
                    title={t('chrome.uploadTray.removeTitle')}
                  >
                    ✕
                  </button>
                )}
              </div>
            </div>
          )
        })}
        {tasks.map((task) => {
          const st = statusMeta(task)
          const isRunning =
            task.status === 'queued' || task.status === 'hashing' || task.status === 'uploading'
          const barColor =
            task.status === 'error'
              ? '#ef4444'
              : task.status === 'done' || task.status === 'deduplicated'
                ? '#10b981'
                : 'var(--accent, #6366f1)'
          return (
            <div
              key={task.id}
              style={{
                padding: '8px 10px',
                borderRadius: 10,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
                display: 'flex',
                flexDirection: 'column',
                gap: 5,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <div
                  style={{
                    fontSize: 12.5,
                    fontWeight: 600,
                    color: 'var(--fg)',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                    flex: 1,
                    minWidth: 0,
                  }}
                  title={task.filename}
                >
                  {task.kind === 'video' ? '🎬' : '🖼'} {task.filename}
                </div>
                <Badge tone={st.tone}>{st.label}</Badge>
              </div>

              {/* 进度条 */}
              <div
                style={{
                  height: 5,
                  borderRadius: 999,
                  background: 'var(--bg3)',
                  overflow: 'hidden',
                }}
              >
                <div
                  style={{
                    height: '100%',
                    width: `${task.status === 'hashing' ? 15 : task.progress}%`,
                    background: barColor,
                    transition: 'width 0.18s ease',
                  }}
                />
              </div>

              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 6,
                  fontSize: 11,
                  color: 'var(--fg3)',
                }}
              >
                <span>
                  {task.status === 'uploading'
                    ? `${fmtSize(task.loadedBytes)} / ${fmtSize(task.size)}${task.speedBps ? ` · ${fmtSpeed(task.speedBps)}` : ''}`
                    : fmtSize(task.size)}
                </span>
                <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                  {isRunning && (
                    <Button size="sm" kind="ghost" onClick={() => cancelTask(task.id)}>
                      {t('common.cancel')}
                    </Button>
                  )}
                  {(task.status === 'error' || task.status === 'canceled') && (
                    <Button size="sm" kind="ghost" onClick={() => retryTask(task.id)}>
                      {t('common.retry')}
                    </Button>
                  )}
                  {!isRunning && (
                    <button
                      type="button"
                      onClick={() => removeTask(task.id)}
                      style={{
                        border: 'none',
                        background: 'transparent',
                        color: 'var(--fg3)',
                        cursor: 'pointer',
                        fontSize: 11.5,
                        padding: '1px 4px',
                      }}
                      title={t('chrome.uploadTray.removeTitle')}
                    >
                      ✕
                    </button>
                  )}
                </div>
              </div>

              {task.error && (
                <div style={{ fontSize: 11.5, color: '#ef4444', lineHeight: 1.4 }}>{task.error}</div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
