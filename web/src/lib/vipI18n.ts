import { t } from '../i18n'

export function localizeVipName(tier?: number | null, fallback?: string | null): string {
  const lvl = typeof tier === 'number' && Number.isFinite(tier) ? Math.trunc(tier) : null
  if (lvl === 99) return t('acctOps.pc.adminBadge')
  if (lvl === 0 || lvl === 1 || lvl === 2 || lvl === 3) return t(`outb.vip.t${lvl}.name`)
  return fallback || ''
}

export function localizeVipBadge(tier?: number | null, fallback?: string | null, isAdmin?: boolean): string {
  if (isAdmin || tier === 99) return t('chrome.user.adminBadge')
  const lvl = typeof tier === 'number' && Number.isFinite(tier) ? Math.trunc(tier) : null
  if (lvl === 0 || lvl === 1 || lvl === 2 || lvl === 3) return t(`outb.vip.t${lvl}.badge`)
  return fallback || t('chrome.user.vip0Badge')
}

export function localizeVipDesc(tier?: number | null, fallback?: string | null): string {
  const lvl = typeof tier === 'number' && Number.isFinite(tier) ? Math.trunc(tier) : null
  if (lvl === 0 || lvl === 1 || lvl === 2 || lvl === 3) return t(`outb.vip.t${lvl}.desc`)
  return fallback || ''
}
