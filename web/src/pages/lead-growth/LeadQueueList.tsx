import { LeadCard } from './LeadCard'
import { Badge, Button, Empty, Select, Stack, fmtNum } from '../../components/ui'
import { t, useLang } from '../../i18n'
import { safeExternalUrl } from '../../lib/safeUrl'
import { parseIntInput } from './helpers'
import type { LeadGrowthController } from './useLeadGrowthController'

export function LeadQueueList({ mode, ctx }: { mode: 'inspect' | 'reply'; ctx: LeadGrowthController }) {
  useLang()
  const {
    allItems, brokenCovers, collapsedGroups, draftAction, filteredItems,
    groupedLeads, itemsHasMore, itemsTotal, leadPageSize, loadMoreItemsAction,
    markCoverBroken, pagedFilteredItems, riskConfig, runDraftSafely, safeLeadPage,
    scanAction, selectedLeadIds, setLeadPage, setLeadPageSize, setSelectedLeadIds,
    showDetails, toggleGroupCollapsed, totalLeadPages, videoCommentCursors, viewMode,
  } = ctx
  return (
    <>
      {filteredItems.length === 0 ? (
        <Empty
          label={t('leadG.queue.emptyLb')}
          hint={
            mode === 'inspect'
              ? showDetails
                ? t('leadG.queue.emptyInspectPro')
                : t('leadG.queue.emptyInspectSimple')
              : showDetails
                ? t('leadG.queue.emptyReplyPro')
                : t('leadG.queue.emptyReplySimple')
          }
        />
      ) : viewMode === 'grouped' ? (
        <Stack gap={12}>
          {groupedLeads.map((group) => {
            const isCollapsed = Boolean(collapsedGroups[group.key])
            const groupCoverBroken = Boolean(brokenCovers[`grp:${group.key}`])
            const nearOrAtLimit =
              group.repliedCount >= riskConfig.max_per_video ||
              (riskConfig.max_per_video >= 2 &&
                group.repliedCount >= riskConfig.max_per_video - 1 &&
                group.repliedCount > 0)
            const draftableIds = group.items
              .filter((x) => x.status === 'new' || x.status === 'drafted')
              .map((x) => x.id)
            const targetGroupDraftIds = draftableIds.length ? draftableIds : group.items.map((x) => x.id)
            const groupCursor = group.awemeId ? videoCommentCursors[group.awemeId] : undefined
            const groupAllPicked = group.items.length > 0 && group.items.every((it) => Boolean(selectedLeadIds[it.id]))

            return (
              <div key={group.key} className="growth-video-group">
                <div className={'growth-video-group-hd' + (isCollapsed ? ' collapsed' : '')}>
                  <div className="growth-video-group-left">
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => toggleGroupCollapsed(group.key)}
                      aria-label={isCollapsed ? t('leadG.queue.expandGroupAria') : t('leadG.queue.collapseGroupAria')}
                      style={{ padding: '4px 7px' }}
                    >
                      {isCollapsed ? '▸' : '▾'}
                    </button>

                    <div className="growth-video-group-thumb">
                      {group.cover && !groupCoverBroken ? (
                        <img
                          src={group.cover}
                          alt=""
                          referrerPolicy="no-referrer"
                          onError={() => markCoverBroken(`grp:${group.key}`)}
                        />
                      ) : (
                        <span aria-hidden="true">{group.roomId && !group.awemeId ? '📺' : '🎬'}</span>
                      )}
                    </div>

                    <div className="growth-video-group-info">
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        {safeExternalUrl(group.videoUrl) ? (
                          <a
                            href={safeExternalUrl(group.videoUrl)}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="growth-source-link"
                            title={group.title}
                            style={{ fontSize: 13.5 }}
                          >
                            {group.title}
                          </a>
                        ) : (
                          <strong style={{ fontSize: 13.5, color: 'var(--fg)' }}>{group.title}</strong>
                        )}
                      </div>

                      <div className="growth-video-sub">
                        {group.authorName &&
                          (safeExternalUrl(group.authorUrl) ? (
                            <a
                              href={safeExternalUrl(group.authorUrl)}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="growth-author-link"
                            >
                              @{group.authorName} ↗
                            </a>
                          ) : (
                            <span>@{group.authorName}</span>
                          ))}
                        {group.commentCount !== undefined && <span>{t('leadG.common.commentsCount', { n: fmtNum(group.commentCount) })}</span>}
                        {group.diggCount !== undefined && <span>{t('leadG.common.likesCount', { n: fmtNum(group.diggCount) })}</span>}
                      </div>
                    </div>
                  </div>

                  <div className="growth-video-group-right">
                    <Badge tone="info">
                      {showDetails
                        ? t('leadG.queue.leadsCountPro', { n: group.items.length })
                        : t('leadG.queue.leadsCountSimple', { n: group.items.length })}
                    </Badge>
                    {showDetails && (
                      <Badge tone={nearOrAtLimit ? 'warn' : 'neutral'}>
                        {t('leadG.queue.repliedQuota', { replied: group.repliedCount, max: riskConfig.max_per_video })}
                      </Badge>
                    )}
                    {safeExternalUrl(group.videoUrl) && (
                      <a
                        href={safeExternalUrl(group.videoUrl)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="growth-source-pill"
                      >
                        {showDetails ? t('leadG.queue.viewOrigPro') : t('leadG.queue.viewOrigSimple')}
                      </a>
                    )}
                    {showDetails && mode === 'inspect' && group.awemeId && groupCursor?.has_more && (
                      <Button
                        size="sm"
                        kind="primary"
                        busy={scanAction.busy}
                        onClick={() =>
                          void scanAction.run({
                            selectedVideos: [
                              {
                                aweme_id: group.awemeId!,
                                desc: group.title,
                                author_name: group.authorName,
                                cover: group.cover,
                                comment_count: group.commentCount ?? 0,
                                digg_count: group.diggCount ?? 0,
                              },
                            ],
                            commentCursors: { [group.awemeId!]: groupCursor.next_cursor },
                          })
                        }
                      >
                        {t('leadG.queue.mineNextPage')}
                      </Button>
                    )}
                    {mode === 'inspect' ? (
                      <Button
                        size="sm"
                        onClick={() =>
                          setSelectedLeadIds((prev) => {
                            const next = { ...prev }
                            for (const it of group.items) next[it.id] = !groupAllPicked
                            return next
                          })
                        }
                      >
                        {groupAllPicked
                          ? t('leadG.queue.unpickGroup')
                          : showDetails
                            ? t('leadG.queue.pickGroupPro')
                            : t('leadG.queue.pickGroupSimple')}
                      </Button>
                    ) : (
                      <Button
                        size="sm"
                        busy={draftAction.busy}
                        disabled={!targetGroupDraftIds.length}
                        onClick={() => runDraftSafely(targetGroupDraftIds, false)}
                      >
                        {showDetails ? t('leadG.queue.genGroupDraftPro') : t('leadG.queue.genGroupDraftSimple')}
                      </Button>
                    )}
                    {showDetails && (
                      <Button size="sm" kind="ghost" onClick={() => toggleGroupCollapsed(group.key)}>
                        {isCollapsed ? t('leadG.common.expand') : t('leadG.common.collapse')}
                      </Button>
                    )}
                  </div>
                </div>

                {!isCollapsed && (
                  <div className="growth-video-group-bd">
                    {group.items.map((item) => <LeadCard key={item.id} item={item} inGroup mode={mode} ctx={ctx} />)}
                  </div>
                )}
              </div>
            )
          })}
        </Stack>
      ) : (
        <Stack gap={12}>{pagedFilteredItems.map((item) => <LeadCard key={item.id} item={item} inGroup={false} mode={mode} ctx={ctx} />)}</Stack>
      )}

      {/* 线索队列翻页控制条 & 服务端历史加载更多 */}
      {(filteredItems.length > leadPageSize || itemsHasMore) && (
        <div className="growth-pagination-bar">
          <div>
            {t('leadG.queue.showingRange', {
              from: filteredItems.length === 0 ? 0 : (safeLeadPage - 1) * leadPageSize + 1,
              to: Math.min(safeLeadPage * leadPageSize, filteredItems.length),
              total: filteredItems.length,
            })}
            {itemsTotal > allItems.length
              ? t('leadG.queue.loadedOfTotal', { loaded: allItems.length, total: itemsTotal })
              : ''}
          </div>

          <div className="growth-pagination-controls">
            {filteredItems.length > leadPageSize && (
              <>
                <Button
                  size="sm"
                  disabled={safeLeadPage <= 1}
                  onClick={() => setLeadPage((p) => Math.max(1, p - 1))}
                >
                  {t('leadG.common.prevPage')}
                </Button>
                <span className="growth-page-indicator">
                  {t('leadG.common.pageOf', { page: safeLeadPage, total: totalLeadPages })}
                </span>
                <Button
                  size="sm"
                  disabled={safeLeadPage >= totalLeadPages}
                  onClick={() => setLeadPage((p) => Math.min(totalLeadPages, p + 1))}
                >
                  {t('leadG.common.nextPage')}
                </Button>
                <div style={{ width: 108 }}>
                  <Select
                    value={String(leadPageSize)}
                    onChange={(v) => {
                      setLeadPageSize(parseIntInput(v, 20, 5))
                      setLeadPage(1)
                    }}
                    options={[
                      { value: '10', label: t('leadG.common.perPage', { n: 10 }) },
                      { value: '20', label: t('leadG.common.perPage', { n: 20 }) },
                      { value: '50', label: t('leadG.common.perPage', { n: 50 }) },
                    ]}
                  />
                </div>
              </>
            )}
            {itemsHasMore && (
              <Button
                size="sm"
                kind="primary"
                busy={loadMoreItemsAction.busy}
                onClick={() => void loadMoreItemsAction.run()}
              >
                {t('leadG.queue.loadMoreBtn', { loaded: allItems.length, total: itemsTotal })}
              </Button>
            )}
          </div>
        </div>
      )}
    </>
  )
}
