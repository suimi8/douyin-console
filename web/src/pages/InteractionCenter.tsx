import { useState, useEffect } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import IM from './IM'
import AIAssistant from './AIAssistant'
import { usePermissions } from '../hooks/usePermissions'
import PageSettings from '../components/settings/PageSettings'
import '../styles/im.css'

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

  useEffect(() => {
    if (qTab && (qTab === 'im' || qTab === 'assistant')) {
      if (qTab === 'im' && !canIM) {
        switchTab('assistant')
      } else if (qTab === 'assistant' && !canAI) {
        switchTab('im')
      } else {
        setActiveTab(qTab)
      }
    }
  }, [qTab, canIM, canAI])

  return (
    <div className="studio-container shell-fluid ic-shell">
      <div className="ic-topbar">
        <div className="ic-seg" role="tablist" aria-label="互动中心模块切换">
          {canIM && (
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === 'im'}
              className={'studio-tab' + (activeTab === 'im' ? ' on' : '')}
              onClick={() => switchTab('im')}
            >
              <span>💬 私信互动</span>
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
              <span>🤖 AI 助手</span>
            </button>
          )}
        </div>

        <div className="ic-quick">
          {activeTab === 'assistant' && canAI && (
            <PageSettings
              prefixes={['ai.', 'websearch.']}
              buttonLabel="⚙️ AI 参数"
              title="AI 助手与联网参数设置"
            />
          )}
          {canAI && (
            <>
              <button
                type="button"
                className="ic-pill-link"
                onClick={() => navigate('/plugins/growth.outbound.suite?tab=radar')}
              >
                📡 线索雷达
              </button>
              <button
                type="button"
                className="ic-pill-link"
                onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}
              >
                📞 AI 外呼
              </button>
            </>
          )}
        </div>
      </div>

      <div className="studio-content ic-body">
        {activeTab === 'im' && canIM ? (
          <IM embedded />
        ) : activeTab === 'assistant' && canAI ? (
          <AIAssistant />
        ) : null}
      </div>
    </div>
  )
}
