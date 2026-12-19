import { useState, useEffect } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { lazyWithRetry } from '../lib/lazyRetry'
import { usePageActive } from '../app/PageActivityContext'
import KeepAliveTab from '../components/KeepAliveTab'

const IM = lazyWithRetry(() => import('./IM'))
const AIAssistant = lazyWithRetry(() => import('./AIAssistant'))
import { usePermissions } from '../hooks/usePermissions'
import { t, useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
import '../styles/im.css'

type TabKey = 'im' | 'assistant'

export default function InteractionCenter(props: { defaultTab?: TabKey }) {
  useLang()
  const { can } = usePermissions()
  const pageActive = usePageActive()
  const loc = useLocation()
  const navigate = useNavigate()
  const canIM = can('im_bot')
  const canAI = can('ai_copywriting')

  const [params, setParams] = useSearchParams()
  const qTab = params.get('tab') as TabKey | null
  const pathTab: TabKey | null =
    loc.pathname === '/im'
      ? 'im'
      : loc.pathname === '/assistant'
        ? 'assistant'
        : null

  const resolveAllowed = (candidate: TabKey | null | undefined): TabKey => {
    const initial = candidate || (canIM ? 'im' : 'assistant')
    if (initial === 'im' && !canIM) return 'assistant'
    if (initial === 'assistant' && !canAI) return 'im'
    return initial
  }

  const [activeTab, setActiveTab] = useState<TabKey>(() =>
    resolveAllowed(qTab || pathTab || props.defaultTab),
  )
  const [visited, setVisited] = useState<Record<TabKey, boolean>>(() => ({
    im: activeTab === 'im',
    assistant: activeTab === 'assistant',
  }))

  const activateTab = (k: TabKey) => {
    const next = resolveAllowed(k)
    setActiveTab(next)
    setVisited((prev) => (prev[next] ? prev : { ...prev, [next]: true }))
  }

  const switchTab = (k: TabKey) => {
    if (k === 'im' && !canIM) return
    if (k === 'assistant' && !canAI) return
    activateTab(k)
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set('tab', k)
      return next
    }, { replace: true })
  }

  useEffect(() => {
    if (!pageActive) return
    if (qTab === 'im' || qTab === 'assistant') {
      if (qTab === 'im' && !canIM) {
        switchTab('assistant')
      } else if (qTab === 'assistant' && !canAI) {
        switchTab('im')
      } else {
        activateTab(qTab)
      }
      return
    }
    if (pathTab) {
      activateTab(pathTab)
    }
  }, [qTab, pathTab, canIM, canAI, pageActive])

  return (
    <div className="studio-container shell-fluid ic-shell" style={{ gap: 6 }}>
      <div className="ic-topbar" style={{ padding: '4px 10px', gap: '6px 10px' }}>
        <div className="ic-seg" role="tablist" aria-label={t('opsEx.ic.ariaTabs')}>
          {canIM && (
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === 'im'}
              className={'studio-tab' + (activeTab === 'im' ? ' on' : '')}
              onClick={() => switchTab('im')}
            >
              <span>{t('opsEx.ic.tabIm')}</span>
            </button>
          )}
          {canAI && (
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === 'assistant'}
              className={'studio-tab' + (activeTab === 'assistant' ? ' on' : '')}
              onClick={() => switchTab('assistant')}
            >
              <span>{t('opsEx.ic.tabAssistant')}</span>
            </button>
          )}
        </div>

        <div className="ic-quick">
          {activeTab === 'assistant' && canAI && (
            <PageSettings
              prefixes={['ai.', 'websearch.']}
              buttonLabel={t('opsEx.ic.aiParamsBtn')}
              title={t('opsEx.ic.aiParamsTitle')}
            />
          )}
          {canAI && (
            <>
              <button
                type="button"
                className="ic-pill-link"
                onClick={() => navigate('/plugins/growth.outbound.suite?tab=radar')}
              >
                {t('opsEx.ic.leadRadar')}
              </button>
              <button
                type="button"
                className="ic-pill-link"
                onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}
              >
                {t('opsEx.ic.outbound')}
              </button>
            </>
          )}
        </div>
      </div>

      <div className="studio-content ic-body" style={{ padding: 0 }}>
        {canIM && (visited.im || activeTab === 'im') && (
          <KeepAliveTab active={activeTab === 'im'}>
            <IM embedded />
          </KeepAliveTab>
        )}
        {canAI && (visited.assistant || activeTab === 'assistant') && (
          <KeepAliveTab active={activeTab === 'assistant'}>
            <AIAssistant embedded />
          </KeepAliveTab>
        )}
      </div>
    </div>
  )
}
