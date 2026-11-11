import { useAuth } from '../AuthContext'

export function usePermissions() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const tier = isAdmin ? 99 : (user?.vip_level ?? 0)
  const features = user?.features ?? []

  const can = (feature: string): boolean => {
    if (isAdmin) return true
    if (features.includes('*')) return true
    switch (feature) {
      case 'base_parse':
        return true
      case 'batch_scrape':
        return tier >= 1
      case 'export_csv':
        return tier >= 1
      case 'live_monitor':
      case 'live_danmaku':
        return tier >= 1
      case 'live_record':
        return tier >= 2
      case 'im_bot':
        return tier >= 2
      case 'ai_copywriting':
        return Boolean(user) // 只要用户登录即可使用 DeepSeek 反代模型
      case 'admin':
        return isAdmin
      default:
        return features.includes(feature)
    }
  }

  const maxAccounts = isAdmin ? 999 : (user?.max_accounts ?? 1)

  const canAddAccount = (currentCount: number): boolean => {
    if (isAdmin) return true
    return currentCount < maxAccounts
  }

  return {
    user,
    tier,
    isAdmin,
    can,
    maxAccounts,
    canAddAccount,
  }
}
