// 全局错误边界：任一页面运行时异常时展示中文降级界面，避免整站白屏。
import React from 'react'
import { getLang, t } from '../i18n'
import { isChunkLoadError, triggerChunkReloadOnce } from '../lib/lazyRetry'

interface Props {
  children: React.ReactNode
  title?: string
}

interface State {
  error: Error | null
}

const styles: Record<string, React.CSSProperties> = {
  page: {
    minHeight: '100vh',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    padding: '24px',
    background: 'var(--bg)',
    color: 'var(--fg)',
  },
  card: {
    width: '100%',
    maxWidth: '560px',
    padding: '28px',
    border: '1px solid var(--line)',
    borderRadius: 'var(--radius, 10px)',
    background: 'var(--bg2)',
    boxShadow: 'var(--shadow-card, 0 4px 20px rgba(0, 0, 0, 0.32))',
  },
  title: {
    margin: 0,
    fontSize: '20px',
    fontWeight: 600,
    lineHeight: 1.4,
    color: 'var(--fg)',
  },
  desc: {
    margin: '10px 0 0',
    fontSize: '14px',
    lineHeight: 1.6,
    color: 'var(--fg2)',
  },
  error: {
    margin: '16px 0 0',
    padding: '12px 14px',
    maxHeight: '180px',
    overflow: 'auto',
    whiteSpace: 'pre-wrap',
    wordBreak: 'break-word',
    fontFamily: 'ui-monospace, SFMono-Regular, Consolas, monospace',
    fontSize: '13px',
    lineHeight: 1.6,
    color: 'var(--err-fg, #fda4af)',
    background: 'var(--err-bg, rgba(244, 63, 94, 0.12))',
    border: '1px solid var(--err-line, rgba(244, 63, 94, 0.28))',
    borderRadius: 'var(--radius-sm, 6px)',
  },
  actions: {
    display: 'flex',
    gap: '10px',
    marginTop: '20px',
  },
  primary: {
    padding: '8px 18px',
    fontSize: '14px',
    fontWeight: 500,
    color: '#ffffff',
    background: 'var(--accent-solid, #3b82f6)',
    border: '1px solid var(--accent-solid, #3b82f6)',
    borderRadius: 'var(--radius-sm, 6px)',
    cursor: 'pointer',
  },
  secondary: {
    padding: '8px 18px',
    fontSize: '14px',
    fontWeight: 500,
    color: 'var(--fg)',
    background: 'transparent',
    border: '1px solid var(--line-strong, rgba(255, 255, 255, 0.16))',
    borderRadius: 'var(--radius-sm, 6px)',
    cursor: 'pointer',
  },
}

export default class ErrorBoundary extends React.Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    console.error('[ErrorBoundary] Runtime error', error, info.componentStack)
    if (isChunkLoadError(error)) {
      triggerChunkReloadOnce()
    }
  }

  private handleReload = (): void => {
    window.location.reload()
  }

  private handleHome = (): void => {
    this.setState({ error: null })
    window.location.hash = '#/dashboard'
  }

  render(): React.ReactNode {
    const { error } = this.state
    if (!error) return this.props.children

    const isChunk = isChunkLoadError(error)
    const lang = getLang()

    return (
      <div style={styles.page} data-lang={lang}>
        <div style={styles.card} role="alert">
          <h2 style={styles.title}>
            {isChunk ? t('shell.errBoundary.chunkTitle') : (this.props.title ?? t('shell.errBoundary.defaultTitle'))}
          </h2>
          <p style={styles.desc}>
            {isChunk
              ? t('shell.errBoundary.chunkDesc')
              : t('shell.errBoundary.defaultDesc')}
          </p>
          {!isChunk && <pre style={styles.error}>{error.message || String(error)}</pre>}
          <div style={styles.actions}>
            <button type="button" style={styles.primary} onClick={this.handleReload}>
              {isChunk ? t('shell.errBoundary.refreshNow') : t('shell.errBoundary.reload')}
            </button>
            <button type="button" style={styles.secondary} onClick={this.handleHome}>
              {t('shell.errBoundary.goHome')}
            </button>
          </div>
        </div>
      </div>
    )
  }
}
