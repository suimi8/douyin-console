import { useState, useEffect } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { t } from '../i18n'
import IM from './IM'
import AIAssistant from './AIAssistant'
import { usePermissions } from '../hooks/usePermissions'
import { Button } from '../components/ui'
import {
  IMIcon,
  AIAssistantIcon,
} from '../components/Icons'

type TabKey = 'im' | 'assistant'

export default function InteractionCenter(props: { defaultTab?: TabKey }) {
  const { can } = usePermissions()
  const navigate = useNavigate()
  const canIM = can('im_bot')
  const canAI = can('ai_copywriting')

  const [params, setParams] = useSearchParams()
  const qTab = params.get('tab') as TabKey | null
  const [activeTab, setActiveTab] = useState<TabKey>(() => {
    const initial = props.defaultTab || qTab || (canIM ? 'im' : 'assistant')
    if (initial === 'im' && !canIM) return 'assistant'
    if (initial === 'assistant' && !canAI) return 'im'
    return initial
  })

  useEffect(() => {
    if (qTab && ['im', 'assistant'].includes(qTab)) {
      if (qTab === 'im' && !canIM) {
        switchTab('assistant')
      } else if (qTab === 'assistant' && !canAI) {
        switchTab('im')
      } else {
        setActiveTab(qTab)
      }
    }
  }, [qTab, canIM, canAI])

  const switchTab = (k: TabKey) => {
    if (k === 'im' && !canIM) return
    if (k === 'assistant' && !canAI) return
    setActiveTab(k)
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set('tab', k)
      return next
    }, { replace: true })
  }

  return (
    <div className="studio-container">
      <div className="studio-tabs-bar" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '6px 14px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          {canIM && (
            <button
              type="button"
              className={'studio-tab' + (activeTab === 'im' ? ' on' : '')}
              onClick={() => switchTab('im')}
            >
              <IMIcon size={16} />
              <span>{t('nav.im')}</span>
            </button>
          )}
          {canAI && (
            <button
              type="button"
              className={'studio-tab' + (activeTab === 'assistant' ? ' on' : '')}
              onClick={() => switchTab('assistant')}
            >
              <AIAssistantIcon size={16} />
              <span>{t('nav.assistant')}</span>
            </button>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginLeft: 'auto' }}>
          <span style={{ fontSize: 12, color: 'var(--text-muted, #888)' }}>
            💡 提示：已接入全链路引流闭环，可直达线索挖掘与 AI 外呼工作台：
          </span>
          {canAI && (
            <>
              <Button size="sm" onClick={() => navigate('/plugins/growth.outbound.suite?tab=radar')}>
                🎯 线索获客雷达
              </Button>
              <Button size="sm" onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}>
                📞 AI 外呼机器人
              </Button>
            </>
          )}
        </div>
      </div>

      <div className="studio-content">
        {canIM && (
          <div style={{ display: activeTab === 'im' ? 'block' : 'none' }}>
            <IM />
          </div>
        )}
        {canAI && (
          <div style={{ display: activeTab === 'assistant' ? 'block' : 'none' }}>
            <AIAssistant />
          </div>
        )}
      </div>
    </div>
  )
}
