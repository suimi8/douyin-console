import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../api'
import { useAuth } from '../AuthContext'
import type { UserVIPProfile, VIPTierConfig } from '../types'
import { toast } from './Toast'

interface VIPCompareModalProps {
  isOpen: boolean
  onClose: () => void
  currentTier?: number
}

export default function VIPCompareModal({ isOpen, onClose, currentTier = 0 }: VIPCompareModalProps) {
  const { user } = useAuth()
  const [profile, setProfile] = useState<UserVIPProfile | null>(null)

  useEffect(() => {
    if (isOpen) {
      api
        .get<{ ok: boolean; vip: UserVIPProfile }>('/api/user/vip')
        .then((res) => {
          if (res && res.vip) setProfile(res.vip)
        })
        .catch(() => {})
    }
  }, [isOpen])

  if (!isOpen) return null

  const resolvedLevel = profile?.vip_level ?? user?.vip_level ?? currentTier
  const isAdmin = user?.role === 'admin' || profile?.role === 'admin' || resolvedLevel >= 99
  const effectiveTier = isAdmin ? 99 : resolvedLevel

  const tiers: VIPTierConfig[] = profile?.all_tiers
    ? [profile.all_tiers[0], profile.all_tiers[1], profile.all_tiers[2], profile.all_tiers[3]].filter(Boolean)
    : [
        {
          tier: 0,
          name: '免费体验版 (VIP0)',
          badge: 'VIP0 体验',
          daily_quota: 20,
          max_accounts: 1,
          max_concurrency: 1,
          features: ['base_parse'],
          desc: '新注册体验账号，支持单条视频/图文基础解析，每日 20 次额度',
        },
        {
          tier: 1,
          name: '创作者会员 (VIP1)',
          badge: 'VIP1 创作者',
          daily_quota: 200,
          max_accounts: 5,
          max_concurrency: 3,
          features: ['base_parse', 'batch_scrape', 'export_csv', 'live_danmaku'],
          desc: '自媒体创作者日常运营，解锁主页批量采集(50条/次)、CSV导出与实时弹幕分析',
        },
        {
          tier: 2,
          name: '专业机构工作室版 (VIP2)',
          badge: 'VIP2 专业',
          daily_quota: 1000,
          max_accounts: 20,
          max_concurrency: 8,
          features: ['base_parse', 'batch_scrape', 'export_csv', 'live_danmaku', 'live_record', 'im_bot', 'ai_copywriting'],
          desc: 'MCN 机构与矩阵工作室，解锁长视频直播录像、智能私信自动互动与高并发采集',
        },
        {
          tier: 3,
          name: '企业旗舰独享版 (VIP3)',
          badge: 'VIP3 旗舰',
          daily_quota: 10000,
          max_accounts: 100,
          max_concurrency: 20,
          features: ['*'],
          desc: '企业级自媒体独享矩阵，超高每日配额(10000次/天)、百号同时托管与全特权优先通道',
        },
      ]

  return createPortal(
    <div
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        right: 0,
        bottom: 0,
        background: 'rgba(15, 23, 42, 0.65)',
        backdropFilter: 'blur(6px)',
        zIndex: 999999,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 20,
      }}
      onClick={onClose}
    >
      <div
        className="card"
        style={{
          width: '950px',
          maxWidth: '96vw',
          maxHeight: '92vh',
          display: 'flex',
          flexDirection: 'column',
          padding: 0,
          overflow: 'hidden',
          boxShadow: '0 20px 40px rgba(0,0,0,0.3)',
          border: '1px solid var(--line)',
          background: 'var(--bg2)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div
          style={{
            padding: '20px 24px',
            borderBottom: '1px solid var(--line)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            background: 'var(--bg3)',
          }}
        >
          <div>
            <h3 style={{ margin: 0, fontSize: 18, fontWeight: 700, display: 'flex', alignItems: 'center', gap: 8 }}>
              <span>💎</span> SaaS 会员等级与特权权益
            </h3>
            <p style={{ margin: '4px 0 0', fontSize: 13, color: 'var(--fg2)' }}>
              清晰分级 · 每日配额自动日切重置 · 独立多租户账号与高并发采集隔离
            </p>
          </div>
          <button
            onClick={onClose}
            style={{
              background: 'none',
              border: 'none',
              fontSize: 22,
              cursor: 'pointer',
              color: 'var(--fg2)',
            }}
          >
            ✕
          </button>
        </div>

        {/* Tiers Grid */}
        <div
          style={{
            flex: 1,
            overflowY: 'auto',
            padding: 24,
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
            gap: 16,
          }}
        >
          {tiers.map((t) => {
            const isCurrent = !isAdmin && t.tier === effectiveTier
            const isLower = !isAdmin && t.tier < effectiveTier
            const isVip3 = t.tier === 3

            return (
              <div
                key={t.tier}
                style={{
                  borderRadius: 8,
                  border: isCurrent
                    ? '2px solid #3b82f6'
                    : isVip3
                    ? '1px solid #f59e0b'
                    : '1px solid var(--line)',
                  background: isCurrent
                    ? 'var(--bg3)'
                    : 'var(--bg2)',
                  padding: 20,
                  display: 'flex',
                  flexDirection: 'column',
                  position: 'relative',
                }}
              >
                {isCurrent && (
                  <div
                    style={{
                      position: 'absolute',
                      top: -10,
                      right: 12,
                      background: '#3b82f6',
                      color: '#fff',
                      fontSize: 10,
                      fontWeight: 700,
                      padding: '2px 8px',
                      borderRadius: 10,
                    }}
                  >
                    当前所享等级
                  </div>
                )}

                <div style={{ fontSize: 16, fontWeight: 800, marginBottom: 4 }}>
                  {t.name}
                </div>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 16, minHeight: 36 }}>
                  {t.desc}
                </div>

                <div
                  style={{
                    padding: '12px 10px',
                    borderRadius: 6,
                    background: 'var(--bg3)',
                    marginBottom: 16,
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                    fontSize: 12,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--fg2)' }}>每日解析额度:</span>
                    <strong style={{ color: t.daily_quota === -1 ? '#10b981' : '#3b82f6' }}>
                      {t.daily_quota === -1 ? '无限次' : `${t.daily_quota} 次/天`}
                    </strong>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--fg2)' }}>账号托管上限:</span>
                    <strong>{t.max_accounts} 个</strong>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--fg2)' }}>最大采集并发:</span>
                    <strong>{t.max_concurrency} 线程</strong>
                  </div>
                </div>

                <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 8, color: 'var(--fg)' }}>
                  特权功能清单:
                </div>
                <ul
                  style={{
                    margin: 0,
                    paddingLeft: 16,
                    fontSize: 12,
                    color: 'var(--fg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                    flex: 1,
                  }}
                >
                  <li style={{ color: 'var(--fg)' }}>单条视频 / 图文去水印解析</li>
                  {t.tier >= 1 ? (
                    <li style={{ color: '#10b981' }}>主页作品批量采集</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>主页作品批量采集</li>
                  )}
                  {t.tier >= 1 ? (
                    <li style={{ color: '#10b981' }}>数据导出 CSV / Excel</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>数据导出 CSV / Excel</li>
                  )}
                  {t.tier >= 1 ? (
                    <li style={{ color: '#10b981' }}>直播间实时弹幕抓取与流动</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>直播间实时弹幕抓取与流动</li>
                  )}
                  {t.tier >= 2 ? (
                    <li style={{ color: '#8b5cf6' }}>直播流长时间录像 (最长120分)</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>直播流长时间录像</li>
                  )}
                  {t.tier >= 2 ? (
                    <li style={{ color: '#8b5cf6' }}>智能私信机器人与自动互动</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>智能私信机器人</li>
                  )}
                  {t.tier >= 3 ? (
                    <li style={{ color: '#f59e0b', fontWeight: 700 }}>独享高并发采集优先队列</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>独享高并发通道</li>
                  )}
                </ul>

                <div style={{ marginTop: 20 }}>
                  {isAdmin ? (
                    <button
                      type="button"
                      disabled
                      className="btn btn-ghost"
                      style={{
                        width: '100%',
                        fontSize: 12,
                        padding: '7px 0',
                        fontWeight: 700,
                        color: '#8b5cf6',
                        background: 'rgba(139, 92, 246, 0.1)',
                        border: '1px solid rgba(139, 92, 246, 0.25)',
                        cursor: 'default',
                        opacity: 1,
                      }}
                    >
                      👑 管理员已含全部特权
                    </button>
                  ) : isCurrent ? (
                    <button
                      type="button"
                      disabled
                      className="btn btn-ghost"
                      style={{
                        width: '100%',
                        fontSize: 12,
                        padding: '7px 0',
                        fontWeight: 700,
                        color: '#3b82f6',
                        background: 'rgba(59, 130, 246, 0.12)',
                        border: '1px solid rgba(59, 130, 246, 0.3)',
                        cursor: 'default',
                        opacity: 1,
                      }}
                    >
                      ✓ 当前生效等级
                    </button>
                  ) : isLower ? (
                    <button
                      type="button"
                      disabled
                      className="btn btn-ghost"
                      style={{
                        width: '100%',
                        fontSize: 12,
                        padding: '7px 0',
                        fontWeight: 600,
                        color: 'var(--fg3)',
                        background: 'var(--bg3)',
                        border: '1px solid var(--line)',
                        cursor: 'not-allowed',
                        opacity: 0.78,
                      }}
                    >
                      ✓ 已拥有更高等级（无需降级）
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() =>
                        toast.info(`如需升级至 ${t.name}，请联系系统管理员或运营主管开通。`, {
                          title: '会员升级申请',
                        })
                      }
                      className="btn btn-primary"
                      style={{
                        width: '100%',
                        fontSize: 12,
                        padding: '7px 0',
                        fontWeight: 600,
                        background: isVip3 ? '#f59e0b' : undefined,
                        borderColor: isVip3 ? '#d97706' : undefined,
                      }}
                    >
                      申请升级至此等级
                    </button>
                  )}
                </div>
              </div>
            )
          })}
        </div>

        {/* Footer Note */}
        <div
          style={{
            padding: '14px 24px',
            borderTop: '1px solid var(--line)',
            background: 'var(--bg3)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontSize: 12,
            color: 'var(--fg2)',
          }}
        >
          <div>
            📌 提示: 会员等级到期后系统将自动优雅降级为 VIP0 体验版，已有绑定的历史账号与数据完整保留。
          </div>
          <button onClick={onClose} className="btn btn-secondary" style={{ padding: '4px 12px', fontSize: 12 }}>
            我知道了
          </button>
        </div>
      </div>
    </div>,
    document.body
  )
}
