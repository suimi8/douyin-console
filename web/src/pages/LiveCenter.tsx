import { t, useLang } from '../i18n'
import Rooms from './Rooms'

export type TabKey = 'rooms'

export default function LiveCenter(_props?: { defaultTab?: TabKey }) {
  useLang()
  return (
    <div className="studio-container" style={{ gap: 0 }}>
      <div
        className="clamp-1"
        title={t('liveStd.k0003')}
        style={{
          padding: '4px 14px',
          fontSize: 12,
          lineHeight: 1.4,
          color: 'var(--fg3)',
          borderBottom: '1px solid var(--line)',
          background: 'transparent',
        }}
      >
        {t('liveStd.k0002')}
      </div>

      <div className="studio-content" style={{ padding: 0 }}>
        <Rooms />
      </div>
    </div>
  )
}
