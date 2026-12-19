// 跨模块一键流转通道（按租户 ownerId 严格隔离，支持懒挂载工作台异步消费）

export const PUBLISH_HANDOFF_EVENT = 'ui:publish-handoff'

export type PublishHandoffPlatform =
  | 'douyin'
  | 'xiaohongshu'
  | 'bilibili'
  | 'kuaishou'
  | 'wechat_channels'
  | (string & {})

export interface PublishHandoffPayload {
  ownerId: string
  platform: PublishHandoffPlatform
  sourceLabel: string
  title?: string
  desc?: string
  tags?: string[]
  mediaAssetIds?: string[]
  coverAssetId?: string
  mediaType?: 'video' | 'images'
  source?: string
  createdAt: number
}

const KEY_PREFIX = 'ui.handoff.publish.v1.'

export function sendPublishHandoff(
  payload: Omit<PublishHandoffPayload, 'createdAt'>,
): void {
  if (!payload.ownerId || !payload.platform) return
  const full: PublishHandoffPayload = { ...payload, createdAt: Date.now() }
  try {
    sessionStorage.setItem(`${KEY_PREFIX}${payload.ownerId}:${payload.platform}`, JSON.stringify(full))
  } catch {
    /* ignore storage quota */
  }
  window.dispatchEvent(new CustomEvent(PUBLISH_HANDOFF_EVENT, { detail: full }))
}

/** 与 sendPublishHandoff 等价的别名，便于调用方语义化写入交接数据。 */
export const setPublishHandoff = sendPublishHandoff

export function consumePublishHandoff(
  ownerId: string | number | undefined | null,
  platform: PublishHandoffPlatform,
): PublishHandoffPayload | null {
  if (!ownerId || !platform) return null
  const key = `${KEY_PREFIX}${ownerId}:${platform}`
  try {
    const raw = sessionStorage.getItem(key)
    if (!raw) return null
    sessionStorage.removeItem(key)
    const parsed = JSON.parse(raw) as PublishHandoffPayload
    if (!parsed || String(parsed.ownerId) !== String(ownerId)) return null
    // 超过 30 分钟的旧交接包自动忽略
    if (Date.now() - (parsed.createdAt || 0) > 30 * 60 * 1000) return null
    return parsed
  } catch {
    return null
  }
}
