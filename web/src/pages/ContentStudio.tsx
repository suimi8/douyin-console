import { useAuth } from '../AuthContext'
import { useNavigate } from 'react-router-dom'
import { useState, useEffect } from 'react'
import { useSearchParams } from 'react-router-dom'
import { t } from '../i18n'
import Parse from './Parse'
import UserBatch from './UserBatch'
import Library from './Library'
import MyContent from './MyContent'
import { usePermissions } from '../hooks/usePermissions'
import {
  ParseIcon,
  UserBatchIcon,
  LibraryIcon,
  MyContentIcon,
} from '../components/Icons'

type TabKey = 'parse' | 'user' | 'library' | 'me'

export default function ContentStudio(props: { defaultTab?: TabKey }) {
  const { isAuthenticated } = useAuth()
  const navigate = useNavigate()
  const { can } = usePermissions()
  const canBatch = can('batch_scrape')

  const [params, setParams] = useSearchParams()
  const qTab = params.get('tab') as TabKey | null
  const [activeTab, setActiveTab] = useState<TabKey>(() => {
    const initial = props.defaultTab || qTab || 'parse'
    return (!canBatch && initial === 'user') ? 'parse' : initial
  })

  useEffect(() => {
    if (qTab && ['parse', 'user', 'library', 'me'].includes(qTab)) {
      if (!canBatch && qTab === 'user') {
        switchTab('parse')
      } else {
        setActiveTab(qTab)
      }
    }
  }, [qTab, canBatch])

  useEffect(() => {
    if (activeTab === 'user' && !canBatch) {
      switchTab('parse')
    }
  }, [activeTab, canBatch])

  const switchTab = (k: TabKey) => {
    if (k === 'user' && !canBatch) return
    if (!isAuthenticated && (k === 'library' || k === 'me' || k === 'user')) {
      navigate('/login?redirect=/content?tab=' + k)
      return
    }
    setActiveTab(k)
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

        {/* 仅在拥有 batch_scrape 权限 (VIP1+) 时才渲染批量采集 Tab，无权用户彻底不渲染 */}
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

        <button
          type="button"
          className={'studio-tab' + (activeTab === 'library' ? ' on' : '')}
          onClick={() => switchTab('library')}
        >
          <LibraryIcon size={16} />
          <span>{t('nav.library')}</span>
        </button>
        <button
          type="button"
          className={'studio-tab' + (activeTab === 'me' ? ' on' : '')}
          onClick={() => switchTab('me')}
        >
          <MyContentIcon size={16} />
          <span>{t('nav.me')}</span>
        </button>
      </div>

      <div className="studio-content">
        <div style={{ display: activeTab === 'parse' ? 'block' : 'none' }}>
          <Parse />
        </div>
        {canBatch && (
          <div style={{ display: activeTab === 'user' ? 'block' : 'none' }}>
            <UserBatch />
          </div>
        )}
        <div style={{ display: activeTab === 'library' ? 'block' : 'none' }}>
          <Library />
        </div>
        <div style={{ display: activeTab === 'me' ? 'block' : 'none' }}>
          <MyContent />
        </div>
      </div>
    </div>
  )
}
