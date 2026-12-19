import { Badge, Button, Card, Empty, Input, Select, Stack, ago, fmtNum } from '../../components/ui'
import { StepStageBanner, StepWizardFooter } from '../../components/StepWizard'
import { t, useLang } from '../../i18n'
import { safeExternalUrl } from '../../lib/safeUrl'
import { getVideoRelevanceMeta, parseIntInput } from './helpers'
import type { RadarStep, VideoSortBy } from './types'
import type { LeadGrowthController } from './useLeadGrowthController'

export function Step2VideoDiscovery({ ctx }: { ctx: LeadGrowthController }) {
  useLang()
  const {
    activeStep, allItems, autoContinuousOnDiscover, brokenCovers, clearDiscoveredPool,
    continuousCap, continuousLoading, discoverBatchCount, discoverDays, discoverHasMore,
    discoverKwInput, discoverMaxKeywords, discoverMeta, discoverSortBy, discoverStats,
    discoverVideosAction, discoveredVideos, displayedVideos, handleNextVideoPage, handleResumeBeyondCap,
    handleStepChange, hasDiscovered, highRelVideoCount, invertVideoSelection, keywordsList,
    markCoverBroken, minRelevanceFilter, navigate, openBatchCommentModal, priorityKeywords,
    riskConfig, safeVideoPage, scanAction, selectAllVideos, selectHighRelevanceVideos,
    selectedVideoCount, selectedVideoIds, selectedVideosList, setAutoContinuousOnDiscover, setContinuousCap,
    setContinuousLoading, setDiscoverDays, setDiscoverKwInput, setDiscoverMaxKeywords, setDiscoverSortBy,
    setMinRelevanceFilter, setSelectedVideoIds, setVideoBrowseMode, setVideoPage, setVideoPageSize,
    setVideoPoolCollapsed, showDetails, step2Done, streamSentinelRef, targetAwemesList, togglePriorityKeyword,
    toggleVideoSelection, totalVideoPages, videoBrowseMode, videoCommentCursors, videoLeadStats,
    videoPageSize, videoPoolCollapsed, wizardSteps,
  } = ctx
  return (
              <>
                {showDetails && (
                  <StepStageBanner
                    stepNumber={2}
                    title={t('leadG.s2.bannerTitle')}
                    subtitle={t('leadG.s2.bannerSub')}
                    actions={
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <Badge tone={selectedVideoCount > 0 ? 'ok' : 'neutral'}>
                          {t('leadG.s2.confirmedBadge', { n: selectedVideoCount })}
                        </Badge>
                        {selectedVideoCount > 0 && (
                          <Button size="sm" onClick={() => openBatchCommentModal(selectedVideosList)}>
                            {t('leadG.s2.batchCommentPro', { n: selectedVideoCount })}
                          </Button>
                        )}
                      </div>
                    }
                  />
                )}

                {/* 视频检索条件与启动控制条 */}
                {showDetails ? (
                  <Card
                    title={t('leadG.s2.searchCardTitlePro')}
                    subtitle={`${t('leadG.s2.searchCardSub', { kw: keywordsList.length })}${targetAwemesList.length > 0 ? t('leadG.s2.searchCardSubLinks', { links: targetAwemesList.length }) : ''}`}
                    actions={
                      <Button
                        size="sm"
                        kind="primary"
                        onClick={() => void discoverVideosAction.run({ append: false })}
                        busy={discoverVideosAction.busy && discoverBatchCount === 0}
                        disabled={
                          discoverVideosAction.busy ||
                          (!priorityKeywords.length && !keywordsList.length && !targetAwemesList.length)
                        }
                      >
                        {discoverVideosAction.busy && discoverBatchCount === 0
                          ? t('leadG.s2.searchingRel')
                          : t('leadG.s2.searchRelBtn')}
                      </Button>
                    }
                  >
                    <div className="growth-discover-box">
                      <div className="field">
                        <div className="hstack" style={{ justifyContent: 'space-between' }}>
                          <span className="field-lb">{t('leadG.s2.priorityKwLb')}</span>
                          {discoverKwInput.trim() && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              onClick={() => setDiscoverKwInput('')}
                            >
                              {t('leadG.common.clear')}
                            </button>
                          )}
                        </div>
                        <Input
                          value={discoverKwInput}
                          onChange={setDiscoverKwInput}
                          placeholder={t('leadG.s2.priorityKwPh', { n: discoverMaxKeywords })}
                        />
                        {keywordsList.length > 0 && (
                          <div className="growth-kw-chips" style={{ marginTop: 4 }}>
                            {keywordsList.slice(0, 12).map((kw) => {
                              const isPriority = priorityKeywords.includes(kw)
                              return (
                                <button
                                  key={kw}
                                  type="button"
                                  className={'growth-kw-chip' + (isPriority ? ' active' : '')}
                                  onClick={() => togglePriorityKeyword(kw)}
                                >
                                  {isPriority ? `✓ ${kw}` : kw}
                                </button>
                              )
                            })}
                          </div>
                        )}
                      </div>

                      <div className="form-grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))' }}>
                        <div className="field">
                          <span className="field-lb">{t('leadG.s2.sortLb')}</span>
                          <Select<VideoSortBy>
                            value={discoverSortBy}
                            onChange={setDiscoverSortBy}
                            options={[
                              { value: 'relevance', label: t('leadG.s2.sortRelPro') },
                              { value: 'comments', label: t('leadG.s2.sortCommentsPro') },
                              { value: 'diggs', label: t('leadG.s2.sortDiggsPro') },
                              { value: 'newest', label: t('leadG.s2.sortNewest') },
                            ]}
                          />
                        </div>
                        <div className="field">
                          <span className="field-lb">{t('leadG.s2.relFilterLb')}</span>
                          <Select
                            value={minRelevanceFilter}
                            onChange={setMinRelevanceFilter}
                            options={[
                              { value: '0', label: t('leadG.s2.relAll') },
                              { value: '45', label: t('leadG.s2.relMid') },
                              { value: '70', label: t('leadG.s2.relHigh') },
                            ]}
                          />
                        </div>
                        <div className="field">
                          <span className="field-lb">{t('leadG.s2.pubTimeLb')}</span>
                          <Select
                            value={discoverDays}
                            onChange={setDiscoverDays}
                            options={[
                              { value: '0', label: t('leadG.s2.daysAllPro') },
                              { value: '7', label: t('leadG.s2.daysN', { n: 7 }) },
                              { value: '30', label: t('leadG.s2.daysN', { n: 30 }) },
                              { value: '90', label: t('leadG.s2.daysN', { n: 90 }) },
                            ]}
                          />
                        </div>
                        <div className="field">
                          <span className="field-lb">{t('leadG.s2.maxKwLb')}</span>
                          <Select
                            value={discoverMaxKeywords}
                            onChange={setDiscoverMaxKeywords}
                            options={[
                              { value: '2', label: t('leadG.s2.nKeywords', { n: 2 }) },
                              { value: '4', label: t('leadG.s2.nKeywords', { n: 4 }) },
                              { value: '6', label: t('leadG.s2.nKeywords', { n: 6 }) },
                            ]}
                          />
                        </div>
                      </div>

                      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                        <label className="growth-mining-check-lb" style={{ fontSize: 12.5 }}>
                          <input
                            type="checkbox"
                            checked={autoContinuousOnDiscover}
                            onChange={(e) => setAutoContinuousOnDiscover(e.target.checked)}
                          />
                          <span>{t('leadG.s2.autoContLb')}</span>
                        </label>
                        <Button
                          kind="primary"
                          onClick={() => void discoverVideosAction.run({ append: false })}
                          busy={discoverVideosAction.busy && discoverBatchCount === 0}
                          disabled={
                            discoverVideosAction.busy ||
                            (!priorityKeywords.length && !keywordsList.length && !targetAwemesList.length)
                          }
                        >
                          {discoverVideosAction.busy && discoverBatchCount === 0
                            ? t('leadG.s2.searchingRel')
                            : t('leadG.s2.searchNowBtn')}
                        </Button>
                      </div>
                    </div>
                  </Card>
                ) : (
                  <Card title={t('leadG.s2.simpleSearchTitle')}>
                    <div className="hstack" style={{ gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                      <div className="field" style={{ flex: '2 1 240px', minWidth: 200 }}>
                        <span className="field-lb">{t('leadG.s2.simpleKwLb')}</span>
                        <Input
                          value={discoverKwInput}
                          onChange={setDiscoverKwInput}
                          placeholder={t('leadG.s2.simpleKwPh')}
                        />
                      </div>
                      <div className="field" style={{ flex: '0 1 150px', minWidth: 130 }}>
                        <span className="field-lb">{t('leadG.s2.sortSimpleLb')}</span>
                        <Select<VideoSortBy>
                          value={discoverSortBy}
                          onChange={setDiscoverSortBy}
                          options={[
                            { value: 'relevance', label: t('leadG.s2.sortRelSimple') },
                            { value: 'comments', label: t('leadG.s2.sortCommentsSimple') },
                            { value: 'diggs', label: t('leadG.s2.sortDiggsSimple') },
                            { value: 'newest', label: t('leadG.s2.sortNewest') },
                          ]}
                        />
                      </div>
                      <div className="field" style={{ flex: '0 1 120px', minWidth: 110 }}>
                        <span className="field-lb">{t('leadG.s2.timeRangeLb')}</span>
                        <Select
                          value={discoverDays}
                          onChange={setDiscoverDays}
                          options={[
                            { value: '0', label: t('leadG.s2.daysAllSimple') },
                            { value: '7', label: t('leadG.s2.daysNSimple', { n: 7 }) },
                            { value: '30', label: t('leadG.s2.daysNSimple', { n: 30 }) },
                            { value: '90', label: t('leadG.s2.daysNSimple', { n: 90 }) },
                          ]}
                        />
                      </div>
                      <Button
                        kind="primary"
                        onClick={() => void discoverVideosAction.run({ append: false })}
                        busy={discoverVideosAction.busy && discoverBatchCount === 0}
                        disabled={
                          discoverVideosAction.busy ||
                          (!priorityKeywords.length && !keywordsList.length && !targetAwemesList.length)
                        }
                      >
                        {discoverVideosAction.busy && discoverBatchCount === 0 ? t('leadG.s2.searchingSimple') : t('leadG.s2.searchSimpleBtn')}
                      </Button>
                    </div>
                  </Card>
                )}

                {/* Panel 1: 相关视频候选池 */}
                {!hasDiscovered && discoveredVideos.length === 0 && !discoverVideosAction.busy ? (
                  <div className="growth-onboarding-banner">
                    <div style={{ flex: '1 1 320px', minWidth: 0 }}>
                      <strong>{showDetails ? t('leadG.s2.onboardProTitle') : t('leadG.s2.onboardSimpleTitle')}</strong>
                      {showDetails ? t('leadG.s2.onboardProBody') : t('leadG.s2.onboardSimpleBody')}
                      {allItems.length > 0 && (
                        <span>{t('leadG.s2.onboardHistory', { n: allItems.length })}</span>
                      )}
                    </div>
                    <Button
                      size="sm"
                      kind="primary"
                      onClick={() => void discoverVideosAction.run({ append: false })}
                      busy={discoverVideosAction.busy}
                      disabled={!priorityKeywords.length && !keywordsList.length && !targetAwemesList.length}
                    >
                      {t('leadG.s2.searchNowShort')}
                    </Button>
                  </div>
                ) : (
                <Card
                  title={
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <span>
                        {showDetails
                          ? t('leadG.s2.poolTitlePro', { n: discoveredVideos.length })
                          : t('leadG.s2.poolTitleSimple', { n: discoveredVideos.length })}
                      </span>
                      {discoveredVideos.length > 0 && (
                        <>
                          {showDetails && <Badge tone="ok">{t('leadG.s2.highRelBadge', { n: highRelVideoCount })}</Badge>}
                          <Badge tone={selectedVideoCount > 0 ? 'info' : 'neutral'}>
                            {t('leadG.s2.pickedBadge', { picked: selectedVideoCount, total: discoveredVideos.length })}
                          </Badge>
                        </>
                      )}
                    </div>
                  }
                  subtitle={
                    showDetails
                      ? discoverMeta?.keywordsTried?.length
                        ? t('leadG.s2.poolSubTried', {
                            kws: discoverMeta.keywordsTried.slice(0, 8).join(', '),
                            more:
                              discoverMeta.keywordsTried.length > 8
                                ? t('leadG.s2.poolSubMoreKws', { n: discoverMeta.keywordsTried.length })
                                : '',
                          })
                        : t('leadG.s2.poolSubPro')
                      : t('leadG.s2.poolSubSimple')
                  }
                  actions={
                    <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                      {discoveredVideos.length > 0 && (
                        <>
                          {showDetails && (
                            <Button
                              size="sm"
                              kind={highRelVideoCount > 0 ? 'primary' : 'default'}
                              disabled={highRelVideoCount === 0}
                              onClick={selectHighRelevanceVideos}
                            >
                              {t('leadG.s2.selectHighRelBtn', { n: highRelVideoCount })}
                            </Button>
                          )}
                          <Button size="sm" kind="ghost" onClick={selectAllVideos}>
                            {t('leadG.common.selectAll')}
                          </Button>
                          <Button size="sm" kind="ghost" onClick={invertVideoSelection}>
                            {t('leadG.common.invertSelect')}
                          </Button>
                          <Button size="sm" kind="ghost" onClick={clearDiscoveredPool}>
                            {t('leadG.common.clear')}
                          </Button>
                          {showDetails && (
                            <>
                              <Button
                                size="sm"
                                kind={continuousLoading ? 'danger' : 'default'}
                                disabled={!continuousLoading && (!discoverHasMore || Boolean(discoverMeta?.verifyCheck))}
                                onClick={() => {
                                  if (continuousLoading) {
                                    setContinuousLoading(false)
                                  } else {
                                    if (discoveredVideos.length >= continuousCap) {
                                      setContinuousCap((prev) => prev + 200)
                                    }
                                    setContinuousLoading(true)
                                  }
                                }}
                              >
                                {continuousLoading ? t('leadG.s2.pauseContBtn') : t('leadG.s2.startContBtn')}
                              </Button>
                              <div className="growth-view-switch" role="group" aria-label={t('leadG.s2.browseAria')}>
                                <button
                                  type="button"
                                  className={'growth-view-btn' + (videoBrowseMode === 'paged' ? ' on' : '')}
                                  onClick={() => setVideoBrowseMode('paged')}
                                >
                                  {t('leadG.s2.browsePaged')}
                                </button>
                                <button
                                  type="button"
                                  className={'growth-view-btn' + (videoBrowseMode === 'stream' ? ' on' : '')}
                                  onClick={() => setVideoBrowseMode('stream')}
                                >
                                  {t('leadG.s2.browseStream')}
                                </button>
                              </div>
                            </>
                          )}
                        </>
                      )}
                      {showDetails && (
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => setVideoPoolCollapsed((v) => !v)}
                        >
                          {videoPoolCollapsed ? t('leadG.s2.expandPool') : t('leadG.s2.collapsePool')}
                        </Button>
                      )}
                    </div>
                  }
                >
                  {(!showDetails || !videoPoolCollapsed) && (
                    <Stack gap={12}>
                      {/* 持续动态加载实时状态条 */}
                      {showDetails && continuousLoading && (
                        <div className="growth-continuous-banner">
                          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                            <span className="growth-continuous-dot" aria-hidden="true" />
                            <span>
                              {t('leadG.s2.contBanner', {
                                batch: discoverBatchCount,
                                total: discoveredVideos.length,
                                high: highRelVideoCount,
                                done: discoverStats.exhaustedKeywords,
                                allKw: discoverStats.totalKeywords || keywordsList.length,
                                fetching: discoverVideosAction.busy ? t('leadG.s2.fetchingNext') : '',
                              })}
                            </span>
                          </div>
                          <Button size="sm" kind="danger" onClick={() => setContinuousLoading(false)}>
                            {t('leadG.s2.pauseLoadBtn')}
                          </Button>
                        </div>
                      )}

                      {showDetails && !continuousLoading && discoverHasMore && discoveredVideos.length >= continuousCap && (
                        <div className="growth-risk-box">
                          <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                            <span className="growth-risk-title">
                              {t('leadG.s2.capReached', { total: discoveredVideos.length, cap: continuousCap })}
                            </span>
                            <Button size="sm" kind="primary" onClick={handleResumeBeyondCap}>
                              {t('leadG.s2.resumeMoreBtn')}
                            </Button>
                          </div>
                        </div>
                      )}

                      {discoverVideosAction.busy && discoveredVideos.length === 0 && (
                        <div className="growth-risk-box">
                          <span className="growth-risk-title">
                            {showDetails ? t('leadG.s2.loadingPro') : t('leadG.s2.loadingSimple')}
                          </span>
                          {showDetails && (
                            <span className="growth-risk-body">
                              {t('leadG.s2.loadingSortHint', {
                                sort:
                                  discoverSortBy === 'relevance'
                                    ? t('leadG.s2.sortShortRel')
                                    : discoverSortBy === 'comments'
                                      ? t('leadG.s2.sortShortComments')
                                      : discoverSortBy === 'diggs'
                                        ? t('leadG.s2.sortShortDiggs')
                                        : t('leadG.s2.sortNewest'),
                                min: minRelevanceFilter,
                              })}
                            </span>
                          )}
                        </div>
                      )}

                      {discoverMeta?.verifyCheck && (
                        <div className="growth-risk-box warn">
                          <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                            <span className="growth-risk-title">
                              {showDetails ? t('leadG.s2.verifyWarnPro') : t('leadG.s2.verifyWarnSimple')}
                            </span>
                            <Button size="sm" onClick={() => navigate('/accounts')}>
                              {t('leadG.common.goAccountsVerify')}
                            </Button>
                          </div>
                        </div>
                      )}

                      {showDetails && discoverMeta?.warnings && discoverMeta.warnings.length > 0 && (
                        <div className="hint" style={{ color: 'var(--warn)' }}>
                          {t('leadG.s2.warnPrefix', { text: discoverMeta.warnings.join('; ') })}
                        </div>
                      )}

                      {!discoverVideosAction.busy && discoveredVideos.length === 0 ? (
                        <Empty
                          label={t('leadG.s2.emptyLb')}
                          hint={showDetails ? t('leadG.s2.emptyHintPro') : t('leadG.s2.emptyHintSimple')}
                        />
                      ) : (
                        <>
                          <div
                            className={
                              'growth-video-grid' + (showDetails && videoBrowseMode === 'stream' ? ' is-stream' : '')
                            }
                          >
                            {displayedVideos.map((video) => {
                              const isSelected = Boolean(selectedVideoIds[video.aweme_id])
                              const localStats = videoLeadStats[video.aweme_id]
                              const capturedCnt = Math.max(video.captured_count ?? 0, localStats?.captured ?? 0)
                              const repliedCnt = Math.max(video.replied_count ?? 0, localStats?.replied ?? 0)
                              const atReplyLimit = repliedCnt >= riskConfig.max_per_video
                              const videoUrl =
                                video.video_url || `https://www.douyin.com/video/${video.aweme_id}`
                              const coverBroken = Boolean(brokenCovers[`vid:${video.aweme_id}`])
                              const relMeta = getVideoRelevanceMeta(video)
                              const commentCursorInfo = videoCommentCursors[video.aweme_id]
                              const displayKeywords =
                                video.relevance_matched_keywords && video.relevance_matched_keywords.length > 0
                                  ? video.relevance_matched_keywords
                                  : video.matched_keywords ?? []

                              return (
                                <div
                                  key={video.aweme_id}
                                  className={'growth-video-card' + (isSelected ? ' selected' : '')}
                                >
                                  <input
                                    type="checkbox"
                                    className="growth-video-check"
                                    checked={isSelected}
                                    onChange={() => toggleVideoSelection(video.aweme_id)}
                                    aria-label={t('leadG.s2.selectVideoAria', { title: video.desc })}
                                  />

                                  <div className="growth-video-thumb">
                                    {video.cover && !coverBroken ? (
                                      <img
                                        src={video.cover}
                                        alt=""
                                        referrerPolicy="no-referrer"
                                        onError={() => markCoverBroken(`vid:${video.aweme_id}`)}
                                      />
                                    ) : (
                                      <span aria-hidden="true">🎬</span>
                                    )}
                                  </div>

                                  <div className="growth-video-body">
                                    {showDetails && (
                                      <div className="growth-relevance-row">
                                        <span className={`growth-relevance-pill ${relMeta.tier}`}>
                                          {relMeta.label}
                                        </span>
                                        {video.is_relevant === false && (
                                          <Badge tone="neutral">{t('leadG.s2.weakRelBadge')}</Badge>
                                        )}
                                      </div>
                                    )}

                                    <div
                                      className="growth-video-title"
                                      title={video.desc}
                                      onClick={() => toggleVideoSelection(video.aweme_id)}
                                    >
                                      {video.desc}
                                    </div>

                                    {showDetails && video.relevance_reason && (
                                      <div className="growth-relevance-reason" title={video.relevance_reason}>
                                        {t('leadG.s2.relReason', { reason: video.relevance_reason })}
                                      </div>
                                    )}

                                    <div className="growth-video-sub">
                                      {video.author_name &&
                                        (safeExternalUrl(video.author_url) ? (
                                          <a
                                            href={safeExternalUrl(video.author_url)}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            className="growth-author-link"
                                          >
                                            @{video.author_name} ↗
                                          </a>
                                        ) : (
                                          <span>@{video.author_name}</span>
                                        ))}
                                      {video.create_time ? <span>{ago(video.create_time)}</span> : null}
                                    </div>

                                    <div className="growth-video-metrics">
                                      <span className="growth-metric-chip">
                                        {t('leadG.common.commentsCount', { n: fmtNum(video.comment_count) })}
                                      </span>
                                      <span className="growth-metric-chip">
                                        {t('leadG.common.likesCount', { n: fmtNum(video.digg_count) })}
                                      </span>
                                      {(showDetails || capturedCnt > 0) && (
                                        <span className={'growth-metric-chip' + (capturedCnt > 0 ? ' is-ok' : '')}>
                                          {showDetails
                                            ? t('leadG.s2.capturedPro', { n: capturedCnt })
                                            : t('leadG.s2.capturedSimple', { n: capturedCnt })}
                                        </span>
                                      )}
                                      {showDetails && (
                                        <span className={'growth-metric-chip' + (atReplyLimit ? ' is-warn' : '')}>
                                          {t('leadG.s2.repliedOnVideo', { replied: repliedCnt, max: riskConfig.max_per_video })}
                                        </span>
                                      )}
                                    </div>

                                    {showDetails && displayKeywords.length > 0 && (
                                      <div className="growth-kw-chips">
                                        {displayKeywords.slice(0, 4).map((kw) => (
                                          <span key={kw} className="growth-kw-chip" style={{ padding: '2px 7px', fontSize: 11 }}>
                                            #{kw}
                                          </span>
                                        ))}
                                      </div>
                                    )}

                                    <div className="growth-video-actions">
                                      {safeExternalUrl(videoUrl) && (
                                        <a
                                          href={safeExternalUrl(videoUrl)}
                                          target="_blank"
                                          rel="noopener noreferrer"
                                          className="growth-source-pill"
                                        >
                                          {showDetails ? t('leadG.s2.origVideoPro') : t('leadG.s2.origVideoSimple')}
                                        </a>
                                      )}
                                      <Button
                                        size="sm"
                                        busy={scanAction.busy}
                                        onClick={async () => {
                                          setSelectedVideoIds((prev) => ({ ...prev, [video.aweme_id]: true }))
                                          const res = await scanAction.run({ selectedVideos: [video] })
                                          if (!showDetails && res) {
                                            handleStepChange('leads')
                                          }
                                        }}
                                      >
                                        {showDetails ? t('leadG.s2.mineOnePro') : t('leadG.s2.mineOneSimple')}
                                      </Button>
                                      <Button
                                        size="sm"
                                        kind="ghost"
                                        onClick={() => openBatchCommentModal([video])}
                                      >
                                        {showDetails ? t('leadG.s2.commentOnePro') : t('leadG.s2.commentOneSimple')}
                                      </Button>
                                      {showDetails && commentCursorInfo?.has_more && (
                                        <Button
                                          size="sm"
                                          kind="primary"
                                          busy={scanAction.busy}
                                          onClick={() =>
                                            void scanAction.run({
                                              selectedVideos: [video],
                                              commentCursors: { [video.aweme_id]: commentCursorInfo.next_cursor },
                                            })
                                          }
                                        >
                                          {t('leadG.queue.mineNextPage')}
                                        </Button>
                                      )}
                                    </div>
                                  </div>
                                </div>
                              )
                            })}

                            {/* 瀑布流模式底部自动加载哨兵 */}
                            {showDetails && videoBrowseMode === 'stream' && (
                              <div ref={streamSentinelRef} className="growth-stream-sentinel">
                                {discoverVideosAction.busy ? (
                                  <span>{t('leadG.s2.streamLoading')}</span>
                                ) : discoverHasMore ? (
                                  <>
                                    <span>
                                      {t('leadG.s2.streamMoreHint', { total: discoveredVideos.length, high: highRelVideoCount })}
                                    </span>
                                    <Button
                                      size="sm"
                                      onClick={() => void discoverVideosAction.run({ append: true })}
                                      busy={discoverVideosAction.busy}
                                    >
                                      {t('leadG.s2.loadMoreNowBtn')}
                                    </Button>
                                  </>
                                ) : (
                                  <span>
                                    {t('leadG.s2.streamAllDone', { total: discoveredVideos.length, high: highRelVideoCount })}
                                  </span>
                                )}
                              </div>
                            )}
                          </div>

                          {/* 翻页控制栏（支持客户端翻页 + 末尾自动拉取服务端下一页） */}
                          {(!showDetails || videoBrowseMode === 'paged') && (
                            <div className="growth-pagination-bar">
                              <div>
                                {showDetails
                                  ? t('leadG.s2.pagedSummaryPro', {
                                      total: discoveredVideos.length,
                                      high: highRelVideoCount,
                                      filtered:
                                        discoverStats.filteredIrrelevant > 0
                                          ? t('leadG.s2.filteredPart', { n: discoverStats.filteredIrrelevant })
                                          : '',
                                      kwProg:
                                        discoverStats.totalKeywords > 0
                                          ? t('leadG.s2.kwProgPart', {
                                              done: discoverStats.exhaustedKeywords,
                                              total: discoverStats.totalKeywords,
                                            })
                                          : '',
                                    })
                                  : t('leadG.s2.pagedSummarySimple', { total: discoveredVideos.length })}
                              </div>

                              <div className="growth-pagination-controls">
                                <Button
                                  size="sm"
                                  disabled={safeVideoPage <= 1}
                                  onClick={() => setVideoPage((p) => Math.max(1, p - 1))}
                                >
                                  {t('leadG.common.prevPage')}
                                </Button>
                                <span className="growth-page-indicator">
                                  {discoverHasMore
                                    ? t('leadG.common.pageOfPlus', { page: safeVideoPage, total: totalVideoPages })
                                    : t('leadG.common.pageOf', { page: safeVideoPage, total: totalVideoPages })}
                                </span>
                                <Button
                                  size="sm"
                                  busy={discoverVideosAction.busy && safeVideoPage >= totalVideoPages}
                                  disabled={safeVideoPage >= totalVideoPages && !discoverHasMore}
                                  onClick={handleNextVideoPage}
                                >
                                  {safeVideoPage >= totalVideoPages && discoverHasMore
                                    ? t('leadG.common.nextPageLoadMore')
                                    : t('leadG.common.nextPage')}
                                </Button>
                                {showDetails && (
                                  <div style={{ width: 108 }}>
                                    <Select
                                      value={String(videoPageSize)}
                                      onChange={(v) => {
                                        setVideoPageSize(parseIntInput(v, 12, 4))
                                        setVideoPage(1)
                                      }}
                                      options={[
                                        { value: '8', label: t('leadG.common.perPage', { n: 8 }) },
                                        { value: '12', label: t('leadG.common.perPage', { n: 12 }) },
                                        { value: '20', label: t('leadG.common.perPage', { n: 20 }) },
                                      ]}
                                    />
                                  </div>
                                )}
                                {discoverHasMore && (
                                  <Button
                                    size="sm"
                                    kind="primary"
                                    busy={discoverVideosAction.busy}
                                    onClick={() => void discoverVideosAction.run({ append: true })}
                                  >
                                    {t('leadG.s2.loadMoreVideosBtn')}
                                  </Button>
                                )}
                              </div>
                            </div>
                          )}

                          {/* 目标视频确认与快捷批量操作条 */}
                          <div className="growth-video-mining-bar">
                            <div className="hstack" style={{ gap: 10, flexWrap: 'wrap', flex: '1 1 280px' }}>
                              <Badge tone={selectedVideoCount > 0 ? 'ok' : 'warn'}>
                                {t('leadG.s2.checkedVideosBadge', { picked: selectedVideoCount, total: discoveredVideos.length })}
                              </Badge>
                              <span className="hint">
                                {selectedVideoCount > 0
                                  ? showDetails
                                    ? t('leadG.s2.miningBarHintPro')
                                    : t('leadG.s2.miningBarHintSimple')
                                  : t('leadG.s2.miningBarNeedPick')}
                              </span>
                            </div>

                            <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                              <Button
                                disabled={selectedVideoCount === 0}
                                onClick={() => openBatchCommentModal(selectedVideosList)}
                              >
                                {showDetails
                                  ? t('leadG.s2.batchCommentPro', { n: selectedVideoCount })
                                  : t('leadG.s2.batchCommentSimple', { n: selectedVideoCount })}
                              </Button>
                              {showDetails ? (
                                <Button
                                  kind="primary"
                                  disabled={!step2Done}
                                  onClick={() => handleStepChange('leads')}
                                >
                                  {t('leadG.s2.confirmToStep3Pro')}
                                </Button>
                              ) : (
                                <Button
                                  kind="primary"
                                  busy={scanAction.busy}
                                  disabled={selectedVideoCount === 0}
                                  onClick={async () => {
                                    const res = await scanAction.run({ selectedVideos: selectedVideosList })
                                    if (res) handleStepChange('leads')
                                  }}
                                >
                                  {scanAction.busy
                                    ? t('leadG.s2.miningBusySimple')
                                    : t('leadG.s2.mineAndNextSimple', { n: selectedVideoCount })}
                                </Button>
                              )}
                            </div>
                          </div>
                        </>
                      )}

                      {discoveredVideos.length === 0 && discoverHasMore && !discoverVideosAction.busy && (
                        <div className="hstack" style={{ justifyContent: 'center' }}>
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => void discoverVideosAction.run({ append: true })}
                          >
                            {t('leadG.s2.continueLoadBtn')}
                          </Button>
                        </div>
                      )}
                    </Stack>
                  )}
                </Card>
                )}

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={
                    showDetails
                      ? t('leadG.wiz.s2LockPro')
                      : t('leadG.wiz.s2LockSimple')
                  }
                  readyHint={
                    selectedVideoCount > 0
                      ? t('leadG.s2.footerReadyPicked', { n: selectedVideoCount })
                      : t('leadG.s2.footerReadyHistory', { n: allItems.length })
                  }
                />
              </>
  )
}
