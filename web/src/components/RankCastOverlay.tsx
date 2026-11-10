/**
 * 全屏人气榜层：铺满 1080×1920 舞台（与推流窗口同尺寸），
 * 只在 `active` 时渲染；播报结束后由推流页自动卸载回大肥鱼画面。
 */
import { t } from '../i18n'
import type { RankCastStatus } from '../lib/rankCast'

const MEDAL: Record<number, string> = { 1: '#ffd76a', 2: '#d7dde6', 3: '#e8a06a' }

function ctxOf(row: { pay_level?: number | null; fans_level?: number | null; diamond?: number | null }): string {
  const bits: string[] = []
  if (row.pay_level) bits.push(t('cast.rank.level', { n: row.pay_level }))
  if (row.fans_level) bits.push(t('cast.rank.fans', { n: row.fans_level }))
  if (row.diamond) bits.push(t('cast.rank.diamond', { n: row.diamond }))
  return bits.join(' · ')
}

export default function RankCastOverlay({ data }: { data: RankCastStatus }) {
  const rows = data.rows.slice(0, 10)
  return (
    <div className="rankcast-root" role="region" aria-label={t('cast.rank.aria')}>
      <div className="rankcast-bg" aria-hidden="true" />
      <header className="rankcast-head">
        <span className="rankcast-live">{t('cast.rank.live')}</span>
        <h1 className="rankcast-title">{data.headline || t('cast.rank.title')}</h1>
        <span className="rankcast-sub">{t('cast.rank.count', { n: rows.length })}</span>
      </header>

      <ol className="rankcast-list">
        {rows.map((row) => (
          <li key={`${row.rank}-${row.uid || row.nickname}`} className="rankcast-row" data-top={row.rank <= 3 ? 'true' : 'false'}>
            <span className="rankcast-no" style={{ color: MEDAL[row.rank] || undefined }}>{row.rank}</span>
            <span className="rankcast-name">{row.nickname}</span>
            <span className="rankcast-meta">{ctxOf(row)}</span>
          </li>
        ))}
      </ol>

      <footer className="rankcast-foot">
        <div className="rankcast-bar" aria-hidden="true">
          <i style={{ width: `${Math.round(Math.max(0, Math.min(1, data.progress)) * 100)}%` }} />
        </div>
        <span className="rankcast-state" data-speech={data.speech}>
          {data.speech === 'speaking' ? t('cast.rank.speaking') : t('cast.rank.will_revert')}
        </span>
      </footer>
    </div>
  )
}