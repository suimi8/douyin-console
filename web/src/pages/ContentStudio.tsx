import { useAuth } from '../AuthContext'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useState, useEffect } from 'react'
import { t, useLang } from '../i18n'
import { lazyWithRetry } from '../lib/lazyRetry'
import { usePageActive } from '../app/PageActivityContext'
import KeepAliveTab from '../components/KeepAliveTab'

import { usePermissions } from '../hooks/usePermissions'
import {
  ParseIcon,
  UserBatchIcon,
  LibraryIcon,
  MyContentIcon,
} from '../components/Icons'

const Parse = lazyWithRetry(() => import('./Parse'))
const UserBatch = lazyWithRetry(() => import('./UserBatch'))
const Library = lazyWithRetry(() => import('./Library'))
const MyContent = lazyWithRetry(() => import('./MyContent'))
const DouyinPublishPanel = lazyWithRetry(() => import('../components/DouyinPublishPanel'))
const OvernightPublishPanel = lazyWithRetry(() => import('../components/OvernightPublishPanel'))
const MediaAssetLibrary = lazyWithRetry(() => import('../components/MediaAssetLibrary'))

type TabKey = 'parse' | 'publish' | 'assets' | 'user' | 'library' | 'me'
const ALL_TABS: TabKey[] = ['parse', 'publish', 'assets', 'user', 'library', 'me']

export default function ContentStudio(props: { defaultTab?: TabKey }) {
  useLang()
  const { isAuthenticated } = useAuth()
  const loc = useLocation()
  const navigate = useNavigate()
  const { can } = usePermissions()
  const pageActive = usePageActive()
  const canBatch = isAuthenticated && can('batch_scrape')

  const [params, setParams] = useSearchParams()
  const qTab = params.get('tab') as TabKey | null
  const pathTab: TabKey | null =
    loc.pathname === '/parse'
      ? 'parse'
      : loc.pathname === '/user'
        ? 'user'
        : loc.pathname === '/library'
          ? 'library'
          : loc.pathname === '/me'
            ? 'me'
            : null

  const resolveAllowedTab = (cand: TabKey | null | undefined): TabKey => {
    const raw: TabKey = cand && ALL_TABS.includes(cand) ? cand : 'parse'
    if (!isAuthenticated) return 'parse'
    if (raw === 'user' && !canBatch) return 'parse'
    return raw
  }

  const [activeTab, setActiveTab] = useState<TabKey>(() =>
    resolveAllowedTab(qTab || pathTab || props.defaultTab),
  )
  const [visited, setVisited] = useState<Record<TabKey, boolean>>(() => {
    const first = resolveAllowedTab(qTab || pathTab || props.defaultTab)
    return {
      parse: first === 'parse',
      publish: first === 'publish',
      assets: first === 'assets',
      user: first === 'user',
      library: first === 'library',
      me: first === 'me',
    }
  })

  useEffect(() => {
    if (!isAuthenticated) {
      setActiveTab('parse')
      setVisited({ parse: true, publish: false, assets: false, user: false, library: false, me: false })
      return
    }
    // Other kept-alive workspaces share the router query; their tabs must not alter this draft.
    if (!pageActive) return
    const target = qTab && ALL_TABS.includes(qTab) ? qTab : pathTab
    if (target) {
      const next = resolveAllowedTab(target)
      setActiveTab(next)
      setVisited((prev) => (prev[next] ? prev : { ...prev, [next]: true }))
    }
  }, [qTab, pathTab, canBatch, isAuthenticated, pageActive])

  useEffect(() => {
    if (activeTab === 'user' && !canBatch) {
      setActiveTab('parse')
      setVisited((prev) => (prev.parse ? prev : { ...prev, parse: true }))
    }
  }, [activeTab, canBatch])

  const switchTab = (k: TabKey) => {
    if (!isAuthenticated && k !== 'parse') {
      navigate('/login?redirect=/content?tab=' + k)
      return
    }
    if (k === 'user' && !canBatch) return
    setActiveTab(k)
    setVisited((prev) => (prev[k] ? prev : { ...prev, [k]: true }))
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set('tab', k)
      return next
    }, { replace: true })
  }

  return (
    <div className="studio-container">
      <div className="studio-tabs-bar">
        <button
          type="button"
          className={'studio-tab' + (activeTab === 'parse' ? ' on' : '')}
          onClick={() => switchTab('parse')}
        >
          <ParseIcon size={16} />
          <span>{t('nav.parse')}</span>
        </button>

        {/* 未登录时不展示需要账号/租户隔离的 Tab（作品发布、统一素材库、批量采集、资料库、我的内容） */}
        {isAuthenticated && (
          <button
            type="button"
            className={'studio-tab' + (activeTab === 'publish' ? ' on' : '')}
            onClick={() => switchTab('publish')}
          >
            <span aria-hidden="true">🚀</span>
            <span>{t('nav.dy_publish')}</span>
          </button>
        )}

        {isAuthenticated && (
          <button
            type="button"
            className={'studio-tab' + (activeTab === 'assets' ? ' on' : '')}
            onClick={() => switchTab('assets')}
          >
            <span aria-hidden="true">📦</span>
            <span>{t('nav.media_assets')}</span>
          </button>
        )}

        {canBatch && (
          <button
            type="button"
            className={'studio-tab' + (activeTab === 'user' ? ' on' : '')}
            onClick={() => switchTab('user')}
          >
            <UserBatchIcon size={16} />
            <span>{t('nav.user')}</span>
          </button>
        )}

        {isAuthenticated && (
          <button
            type="button"
            className={'studio-tab' + (activeTab === 'library' ? ' on' : '')}
            onClick={() => switchTab('library')}
          >
            <LibraryIcon size={16} />
            <span>{t('nav.library')}</span>
          </button>
        )}
        {isAuthenticated && (
          <button
            type="button"
            className={'studio-tab' + (activeTab === 'me' ? ' on' : '')}
            onClick={() => switchTab('me')}
          >
            <MyContentIcon size={16} />
            <span>{t('nav.me')}</span>
          </button>
        )}
      </div>

      <div className="studio-content">
        {(visited.parse || activeTab === 'parse') && (
          <KeepAliveTab active={activeTab === 'parse'}>
            <Parse />
          </KeepAliveTab>
        )}
        {isAuthenticated && (visited.publish || activeTab === 'publish') && (
          <KeepAliveTab active={activeTab === 'publish'} style={{ padding: '14px 2px', display: 'flex', flexDirection: 'column', gap: 18 }}>
            <DouyinPublishPanel />
            <OvernightPublishPanel />
          </KeepAliveTab>
        )}
        {isAuthenticated && (visited.assets || activeTab === 'assets') && (
          <KeepAliveTab active={activeTab === 'assets'} style={{ padding: '14px 2px' }}>
            <MediaAssetLibrary sourcePlatform="douyin" uploadSource="douyin_upload" />
          </KeepAliveTab>
        )}
        {canBatch && (visited.user || activeTab === 'user') && (
          <KeepAliveTab active={activeTab === 'user'}>
            <UserBatch />
          </KeepAliveTab>
        )}
        {isAuthenticated && (visited.library || activeTab === 'library') && (
          <KeepAliveTab active={activeTab === 'library'}>
            <Library />
          </KeepAliveTab>
        )}
        {isAuthenticated && (visited.me || activeTab === 'me') && (
          <KeepAliveTab active={activeTab === 'me'}>
            <MyContent />
          </KeepAliveTab>
        )}
      </div>
    </div>
  )
}
