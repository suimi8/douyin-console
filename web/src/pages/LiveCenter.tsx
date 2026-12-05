import Rooms from './Rooms'

export type TabKey = 'rooms'

export default function LiveCenter(_props?: { defaultTab?: TabKey }) {
  return (
    <div className="studio-container">
      {/* 头部提示栏：明确告知已被拆解为独立插件的功能位置 */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 8,
          padding: '8px 16px',
          background: 'var(--bg-subtle, rgba(0,0,0,0.02))',
          borderBottom: '1px solid var(--line, #eee)',
          fontSize: 13,
        }}
      >
        <span style={{ fontWeight: 600, color: 'var(--text-main, #333)' }}>
          📡 直播间监控与采集调度中心
        </span>
        <span style={{ fontSize: 12, color: 'var(--text-muted, #888)' }}>
          💡 提示：直播伴侣推流、自动录制、人气榜投屏、弹幕抽奖、告警推送与小黄车榜单已整合至「插件功能」中的「直播全能运维套件」与「电商带货与数据洞察」，可前往插件市场按需安装。
        </span>
      </div>

      <div className="studio-content" style={{ padding: '12px 16px' }}>
        <Rooms />
      </div>
    </div>
  )
}
