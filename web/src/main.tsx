import React from 'react'
import ReactDOM from 'react-dom/client'
import { HashRouter } from 'react-router-dom'
import App from './App'
import { AccountProvider } from './AccountContext'
import { AuthProvider } from './AuthContext'
import { PlatformProvider } from './PlatformContext'
import { MediaUploadProvider } from './MediaUploadContext'
import { ViewModeProvider } from './hooks/useViewMode'
import WhaleCast from './pages/WhaleCast'
import BackgroundUploadTray from './components/BackgroundUploadTray'
import BackgroundRenderTray from './components/BackgroundRenderTray'
import ErrorBoundary from './components/ErrorBoundary'
import { ToastViewport } from './components/Toast'
import { isCastEntry } from './lib/castMode'
import { bootstrapTokenFromUrl } from './api'
import { initTheme } from './theme'
import { initLang, t } from './i18n'
import { initAntiDebug } from './lib/antiDebug'
import { initDeviceFingerprint } from './lib/fingerprint'
import { triggerChunkReloadOnce } from './lib/lazyRetry'
import './styles.css'

// Vite 动态模块预加载失败拦截（通常发生在重新构建后旧标签页请求了已更新的哈希 chunk）：
// 阻止未捕获异常并执行带防死循环节流的整页重载，拉取最新 index.html。
window.addEventListener('vite:preloadError', (event) => {
  event.preventDefault()
  triggerChunkReloadOnce()
})

// 主题要在首帧前应用，避免闪一下错误配色。
initTheme()
initLang()
initAntiDebug()
initDeviceFingerprint()

// 桌面启动器 (python -m console.desktop) 会用 `#token=xxx` 打开窗口。
// 必须在 HashRouter 初始化之前取走 —— 否则 fragment 会被当成路由路径。
bootstrapTokenFromUrl()

// 兼容直接访问 /live、/parse 这类路径：HashRouter 只认 #，浏览器地址栏里的
// pathname 会被忽略并落到 /dashboard。这里把 pathname 原样挪进 hash，
// 刷新/收藏/从外部链接进入都能到正确页面；未知路径交给 App 的 * 兜底。
if (!window.location.hash && window.location.pathname !== '/') {
  const path = window.location.pathname.replace(/^\/+/, '')
  if (path) {
    window.history.replaceState(
      null,
      '',
      '/#/' + path + (window.location.search || ''),
    )
  }
}

// 推流专用页：归一化之后按位置二选一，命中即渲染裸根（不包 HashRouter /
// AccountProvider），从结构上避免 login_check 与 401 横幅（design ADR-A）。
const isCast = isCastEntry(window.location.pathname, window.location.hash)

// 用 HashRouter: 构建产物由 FastAPI 直接静态托管, 没有服务端 rewrite 配置,
// hash 路由可以避免刷新子路由时 404。
ReactDOM.createRoot(document.getElementById('root')!).render(
  isCast ? (
    <React.StrictMode>
      <ErrorBoundary title={t('shell.castErrorTitle')}>
        <WhaleCast />
        <ToastViewport />
      </ErrorBoundary>
    </React.StrictMode>
  ) : (
    <React.StrictMode>
      <ErrorBoundary>
        <HashRouter>
          <AuthProvider>
            <ViewModeProvider>
              <PlatformProvider>
                <AccountProvider>
                  <MediaUploadProvider>
                    <App />
                    <BackgroundUploadTray />
                    <BackgroundRenderTray />
                  </MediaUploadProvider>
                </AccountProvider>
              </PlatformProvider>
            </ViewModeProvider>
          </AuthProvider>
        </HashRouter>
        <ToastViewport />
      </ErrorBoundary>
    </React.StrictMode>
  ),
)
