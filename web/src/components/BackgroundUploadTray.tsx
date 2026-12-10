// 右下角全局悬浮「后台上传管理器」浮窗：
//   - 与 MediaUploadProvider 绑定在应用根节点，切换平台、切换页面或关闭弹窗后上传持续进行；
//   - 实时展示每个文件的哈希查重 / 上传百分比 / 传输速率 / 秒传去重复用 / 失败重试与取消控制；
//   - 可最小化为紧凑胶囊，不遮挡正常创作操作。

import { useMediaUpload, type MediaUploadTask } from '../MediaUploadContext'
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
      return { label: '排队等待', tone: 'neutral' }
    case 'hashing':
      return { label: '哈希查重中…', tone: 'info' }
    case 'uploading':
      return { label: `后台上传 ${task.progress}%`, tone: 'info' }
    case 'deduplicated':
      return { label: '⚡ 已存在 · 秒传去重', tone: 'ok' }
    case 'done':
      return { label: '✓ 已入库', tone: 'ok' }
    case 'error':
      return { label: '上传失败', tone: 'bad' }
    case 'canceled':
      return { label: '已取消', tone: 'warn' }
  }
}

export default function BackgroundUploadTray() {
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

  if (!trayOpen || tasks.length === 0) return null

  const doneCount = tasks.filter((t) => t.status === 'done' || t.status === 'deduplicated').length
  const dedupCount = tasks.filter((t) => t.status === 'deduplicated').length
  const errCount = tasks.filter((t) => t.status === 'error').length
  const avgPct =
    tasks.length > 0
      ? Math.round(tasks.reduce((acc, t) => acc + (t.progress || 0), 0) / tasks.length)
      : 0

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
        title="点击展开后台上传队列"
      >
        <span>{activeCount > 0 ? '📤' : errCount > 0 ? '⚠️' : '✅'}</span>
        <span>
          {activeCount > 0
            ? `后台上传中 ${doneCount}/${tasks.length} · ${avgPct}%`
            : `上传完成 ${doneCount}/${tasks.length}${dedupCount > 0 ? `（去重 ${dedupCount}）` : ''}`}
        </span>
        <span style={{ fontSize: 11, color: 'var(--accent, #6366f1)' }}>展开 ▲</span>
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
        width: 390,
        maxWidth: 'calc(100vw - 28px)',
        maxHeight: '62vh',
        display: 'flex',
        flexDirection: 'column',
        borderRadius: 14,
        background: 'var(--bg)',
        border: '1px solid var(--line)',
        boxShadow: '0 16px 40px rgba(0,0,0,0.26)',
        overflow: 'hidden',
      }}
      role="region"
      aria-label="后台素材上传管理器"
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
            {activeCount > 0 ? '📤 后台异步上传中' : '✅ 后台上传任务'}
          </strong>
          <Badge tone={activeCount > 0 ? 'info' : errCount > 0 ? 'warn' : 'ok'}>
            {doneCount}/{tasks.length}
          </Badge>
          {dedupCount > 0 && <Badge tone="ok">去重 {dedupCount}</Badge>}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          {doneCount + errCount > 0 && (
            <button
              type="button"
              onClick={clearFinished}
              style={{
                border: 'none',
                background: 'transparent',
                color: 'var(--fg3)',
                fontSize: 11.5,
                cursor: 'pointer',
                padding: '2px 6px',
              }}
              title="清除已完成和失败记录（不影响正在上传的任务）"
            >
              清空已完成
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
            title="最小化到后台胶囊"
          >
            ─
          </button>
          {activeCount === 0 && (
            <button
              type="button"
              onClick={() => setTrayOpen(false)}
              style={{
                border: 'none',
                background: 'transparent',
                color: 'var(--fg2)',
                fontSize: 13,
                cursor: 'pointer',
                padding: '2px 6px',
              }}
              title="隐藏浮窗"
            >
              ✕
            </button>
          )}
        </div>
      </div>

      {/* 后台运行提示条 */}
      {activeCount > 0 && (
        <div
          style={{
            padding: '5px 14px',
            fontSize: 11.5,
            color: 'var(--fg3)',
            background: 'color-mix(in srgb, var(--accent, #6366f1) 6%, var(--bg))',
            borderBottom: '1px solid var(--line)',
          }}
        >
          可随时切换页面或继续编辑文案，上传会在后台异步完成并自动去重入库。
        </div>
      )}

      {/* 任务列表 */}
      <div style={{ overflowY: 'auto', padding: '8px 12px', display: 'flex', flexDirection: 'column', gap: 8 }}>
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
                      取消
                    </Button>
                  )}
                  {(task.status === 'error' || task.status === 'canceled') && (
                    <Button size="sm" kind="ghost" onClick={() => retryTask(task.id)}>
                      重试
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
                      title="移除此记录"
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
