import { useState, useEffect } from 'react'
import { useSearchParams } from 'react-router-dom'
import { t, useLang } from '../i18n'
import Settings from './Settings'
import Plugins from './Plugins'
import Capability from './Capability'
import Alerts from './Alerts'
import {
  SettingsIcon,
  PluginsIcon,
  CapabilityIcon,
  AlertsIcon,
} from '../components/Icons'

type TabKey = 'settings' | 'plugins' | 'capability' | 'alerts'

export default function AdminCenter(props: { defaultTab?: TabKey }) {
  useLang()
  const [params, setParams] = useSearchParams()
  const qTab = params.get('tab') as TabKey | null
  const [activeTab, setActiveTab] = useState<TabKey>(
    props.defaultTab || qTab || 'settings'
  )

  useEffect(() => {
    if (qTab && ['settings', 'plugins', 'capability', 'alerts'].includes(qTab)) {
      setActiveTab(qTab)
    }
  }, [qTab])

  const switchTab = (k: TabKey) => {
    setActiveTab(k)
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set('tab', k)
      return next
    }, { replace: true })
  }

  return (
    <div className="studio-container admin-mode shell-fluid">
      <div className="admin-banner-bar">
        <div className="admin-banner-info">
          <SettingsIcon size={18} />
          <div>
            <span className="admin-banner-title">{t('portal.admin_title')}</span>
            <span className="admin-banner-desc">{t('acctOps.adminCenter.desc')}</span>
          </div>
        </div>
      </div>

      <div className="studio-tabs-bar">
        <button
          type="button"
          className={'studio-tab' + (activeTab === 'settings' ? ' on' : '')}
          onClick={() => switchTab('settings')}
        >
          <SettingsIcon size={16} />
          <span>{t('nav.settings')}</span>
        </button>
        <button
          type="button"
          className={'studio-tab' + (activeTab === 'plugins' ? ' on' : '')}
          onClick={() => switchTab('plugins')}
        >
          <PluginsIcon size={16} />
          <span>{t('nav.plugins')}</span>
        </button>
        <button
          type="button"
          className={'studio-tab' + (activeTab === 'capability' ? ' on' : '')}
          onClick={() => switchTab('capability')}
        >
          <CapabilityIcon size={16} />
          <span>{t('nav.capability')}</span>
        </button>
        <button
          type="button"
          className={'studio-tab' + (activeTab === 'alerts' ? ' on' : '')}
          onClick={() => switchTab('alerts')}
        >
          <AlertsIcon size={16} />
          <span>{t('nav.alerts')}</span>
        </button>
      </div>

      <div className="studio-content">
        <div style={{ display: activeTab === 'settings' ? 'block' : 'none' }}>
          <Settings />
        </div>
        <div style={{ display: activeTab === 'plugins' ? 'block' : 'none' }}>
          <Plugins />
        </div>
        <div style={{ display: activeTab === 'capability' ? 'block' : 'none' }}>
          <Capability />
        </div>
        <div style={{ display: activeTab === 'alerts' ? 'block' : 'none' }}>
          <Alerts />
        </div>
      </div>
    </div>
  )
}
