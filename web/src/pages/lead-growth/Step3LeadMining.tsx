import { LeadQueueList } from './LeadQueueList'
import { Badge, Button, Card, Input, Select, Stack } from '../../components/ui'
import { StepStageBanner, StepWizardFooter } from '../../components/StepWizard'
import { t, useLang } from '../../i18n'
import { getMatchModeLabel } from './constants'
import type { MatchMode, RadarStep } from './types'
import type { LeadGrowthController } from './useLeadGrowthController'

export function Step3LeadMining({ ctx }: { ctx: LeadGrowthController }) {
  useLang()
  const {
    activeFilterTabs, activeStep, allItems, autoDraftOnScan, clearLeadSelection,
    commentsPerVideo, filteredItems, handleExportCsv, handleStepChange, intentTagFilter,
    intentTagFilterOptions, ipCounts, ipFilter, ipFilterOptions, itemsTotal,
    keywordsList, matchMode, navigate, onlyHighRelevance, onlyHighScoreLeads,
    onlyReplyAndDm, pagedFilteredItems, replyAndDmCount, scanAction, scanIpFilter,
    scanResult, scanTriggeredVerify, searchQuery, selectCurrentPageLeads, selectedLeadCount,
    selectedVideoCount, selectedVideosList, setAutoDraftOnScan, setCommentsPerVideo, setIntentTagFilter,
    setIpFilter, setLastScanResult, setMatchMode, setOnlyHighRelevance, setOnlyHighScoreLeads,
    setOnlyReplyAndDm, setScanIpFilter, setSearchQuery, setStatusFilter, setViewMode,
    showDetails, stats, statusFilter, targetAwemesList, targetRoomsList,
    viewMode, wizardSteps,
  } = ctx
  return (
              <>
                {showDetails ? (
                  <StepStageBanner
                    stepNumber={3}
                    title={t('leadG.s3.bannerTitle')}
                    subtitle={t('leadG.s3.bannerSub')}
                    actions={
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="ghost" onClick={() => handleStepChange('videos')}>
                          {t('leadG.s3.backToVideosPro')}
                        </Button>
                        <Button size="sm" disabled={filteredItems.length === 0} onClick={handleExportCsv}>
                          {t('leadG.s3.exportCsvFull')}
                        </Button>
                      </div>
                    }
                  />
                ) : null}

                {/* 评论深挖触发栏 */}
                {showDetails ? (
                  <Card
                    title={t('leadG.s3.triggerTitle')}
                    subtitle={
                      selectedVideoCount > 0
                        ? t('leadG.s3.triggerSubPicked', { n: selectedVideoCount })
                        : t('leadG.s3.triggerSubNone')
                    }
                    actions={
                      <Button size="sm" kind="ghost" onClick={() => handleStepChange('videos')}>
                        {t('leadG.s3.manageVideosBtn', { n: selectedVideoCount })}
                      </Button>
                    }
                  >
                    <Stack gap={12}>
                      {selectedVideoCount > 0 && (
                        <div className="growth-kw-chips">
                          <span className="hint" style={{ fontSize: 12 }}>{t('leadG.s3.selectedVideosLb')}</span>
                          {selectedVideosList.slice(0, 4).map((v) => (
                            <span key={v.aweme_id} className="growth-kw-chip active" title={v.desc}>
                              🎬 {v.desc.length > 22 ? `${v.desc.slice(0, 22)}…` : v.desc}
                            </span>
                          ))}
                          {selectedVideoCount > 4 && (
                            <Badge tone="info">{t('leadG.s3.moreVideosBadge', { n: selectedVideoCount - 4 })}</Badge>
                          )}
                        </div>
                      )}

                      <div className="growth-video-mining-bar" style={{ position: 'static' }}>
                        <div className="growth-mining-controls">
                          <div className="growth-mining-field mode">
                            <span className="field-lb">{t('leadG.s3.matchModeLb')}</span>
                            <Select<MatchMode>
                              value={matchMode}
                              onChange={setMatchMode}
                              options={[
                                { value: 'intent', label: t('leadG.s3.matchIntentOpt') },
                                { value: 'keyword', label: t('leadG.s3.matchKwOpt') },
                                { value: 'all', label: t('leadG.s3.matchAllOpt') },
                              ]}
                            />
                          </div>

                          <div className="growth-mining-field limit">
                            <span className="field-lb">{t('leadG.s3.perVideoLb')}</span>
                            <Select
                              value={commentsPerVideo}
                              onChange={setCommentsPerVideo}
                              options={[
                                { value: '30', label: t('leadG.s1.countItems', { n: 30 }) },
                                { value: '60', label: t('leadG.s1.countItems', { n: 60 }) },
                                { value: '100', label: t('leadG.s1.countItems', { n: 100 }) },
                                { value: '200', label: t('leadG.s1.countItems', { n: 200 }) },
                              ]}
                            />
                          </div>

                          <div className="growth-mining-field ip">
                            <span className="field-lb">{t('leadG.s3.ipFilterLb')}</span>
                            <Input
                              value={scanIpFilter}
                              onChange={setScanIpFilter}
                              placeholder={t('leadG.s3.ipFilterPhPro')}
                            />
                          </div>
                        </div>

                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <Button
                            kind="primary"
                            busy={scanAction.busy}
                            disabled={selectedVideoCount === 0}
                            onClick={() => void scanAction.run({ selectedVideos: selectedVideosList })}
                          >
                            {scanAction.busy
                              ? t('leadG.s3.miningSelectedBusy')
                              : t('leadG.s3.mineSelectedBtn', { n: selectedVideoCount })}
                          </Button>
                          <Button
                            onClick={() => void scanAction.run({ legacy: true })}
                            busy={scanAction.busy}
                            disabled={!keywordsList.length && !targetAwemesList.length && !targetRoomsList.length}
                          >
                            {scanAction.busy ? t('leadG.s3.miningLegacyBusy') : t('leadG.s3.mineLegacyBtn')}
                          </Button>
                        </div>

                        <div className="growth-mining-checks">
                          <label className="growth-mining-check-lb">
                            <input
                              type="checkbox"
                              checked={onlyHighRelevance}
                              onChange={(e) => setOnlyHighRelevance(e.target.checked)}
                            />
                            <span>{t('leadG.s3.onlyHighRelChk')}</span>
                          </label>
                          <label className="growth-mining-check-lb">
                            <input
                              type="checkbox"
                              checked={autoDraftOnScan}
                              onChange={(e) => setAutoDraftOnScan(e.target.checked)}
                            />
                            <span>{t('leadG.s3.autoDraftChk')}</span>
                          </label>
                        </div>
                      </div>
                    </Stack>
                  </Card>
                ) : (
                  <div
                    className="card"
                    style={{
                      padding: '10px 14px',
                      display: 'flex',
                      flexDirection: 'row',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 10,
                      flexWrap: 'wrap',
                    }}
                  >
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                      <Badge tone={selectedVideoCount > 0 ? 'info' : 'neutral'}>
                        {selectedVideoCount > 0
                          ? t('leadG.s3.simplePickedBadge', { n: selectedVideoCount })
                          : t('leadG.s3.simpleNoneBadge')}
                      </Badge>
                      <div style={{ width: 230 }}>
                        <Input
                          value={scanIpFilter}
                          onChange={setScanIpFilter}
                          placeholder={t('leadG.s3.ipFilterPhSimple')}
                        />
                      </div>
                    </div>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Button size="sm" kind="ghost" onClick={() => handleStepChange('videos')}>
                        {t('leadG.s3.backToVideosSimple')}
                      </Button>
                      <Button
                        size="sm"
                        kind="primary"
                        busy={scanAction.busy}
                        disabled={selectedVideoCount === 0 && !keywordsList.length && !targetAwemesList.length}
                        onClick={() =>
                          void scanAction.run(
                            selectedVideoCount > 0 ? { selectedVideos: selectedVideosList } : { legacy: true },
                          )
                        }
                      >
                        {scanAction.busy
                          ? t('leadG.s3.simpleMiningBusy')
                          : selectedVideoCount > 0
                            ? t('leadG.s3.simpleMineSelectedBtn', { n: selectedVideoCount })
                            : t('leadG.s3.simpleMineQuickBtn')}
                      </Button>
                    </div>
                  </div>
                )}

                {/* 本次深挖 / 扫描结果摘要 */}
                {scanResult && (
                  <div
                    className="card"
                    style={{
                      padding: '10px 14px',
                      background: scanTriggeredVerify || scanResult.partial ? 'var(--warn-bg)' : 'var(--ok-bg)',
                      borderColor: scanTriggeredVerify || scanResult.partial ? 'var(--warn-line)' : 'var(--ok-line)',
                      fontSize: 12.5,
                    }}
                  >
                    <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4, flexWrap: 'wrap', gap: 8 }}>
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <strong style={{ fontSize: 13 }}>
                          {scanTriggeredVerify
                            ? showDetails
                              ? t('leadG.s3.scanVerifyPro')
                              : t('leadG.s3.scanVerifySimple')
                            : scanResult.partial
                              ? t('leadG.s3.scanPartialTitle')
                              : t('leadG.s3.scanDoneTitle')}
                        </strong>
                        {showDetails && scanResult.match_mode && (
                          <Badge tone="info">
                            {getMatchModeLabel(scanResult.match_mode)}
                          </Badge>
                        )}
                        {showDetails && scanResult.elapsed_s !== undefined && (
                          <span className="hint">{t('leadG.s3.elapsedSec', { s: Number(scanResult.elapsed_s).toFixed(1) })}</span>
                        )}
                      </div>
                      <Button size="sm" kind="ghost" onClick={() => setLastScanResult(null)}>
                        {t('leadG.common.collapse')}
                      </Button>
                    </div>
                    {showDetails ? (
                      <div>
                        {t('leadG.s3.scanStatsPro', {
                          videos: scanResult.scanned_videos ?? 0,
                          comments: scanResult.scanned_comments ?? 0,
                          danmaku: scanResult.scanned_danmaku ? t('leadG.s3.statDanmaku', { n: scanResult.scanned_danmaku }) : '',
                          inserted: scanResult.inserted ?? scanResult.new_leads ?? scanResult.matched ?? scanResult.matched_leads ?? 0,
                          high: scanResult.high_relevance_inserted !== undefined ? t('leadG.s3.statHighRel', { n: scanResult.high_relevance_inserted }) : '',
                          low: scanResult.filtered_low_relevance && scanResult.filtered_low_relevance > 0 ? t('leadG.s3.statFilteredLow', { n: scanResult.filtered_low_relevance }) : '',
                          drafted: scanResult.auto_drafted && scanResult.auto_drafted > 0 ? t('leadG.s3.statAutoDrafted', { n: scanResult.auto_drafted }) : '',
                          dup: (scanResult.duplicates ?? scanResult.dedup_skipped) ? t('leadG.s3.statDup', { n: scanResult.duplicates ?? scanResult.dedup_skipped }) : '',
                          ip: scanResult.ip_filtered && scanResult.ip_filtered > 0 ? t('leadG.s3.statIp', { n: scanResult.ip_filtered }) : '',
                        })}
                      </div>
                    ) : (
                      <div>
                        {t('leadG.s3.scanStatsSimple', {
                          videos: scanResult.scanned_videos ?? 0,
                          inserted: scanResult.inserted ?? scanResult.new_leads ?? scanResult.matched ?? scanResult.matched_leads ?? 0,
                        })}
                      </div>
                    )}
                    {showDetails && scanResult.partial && (
                      <div style={{ marginTop: 4, color: 'var(--fg2)', lineHeight: 1.5 }}>
                        {t('leadG.s3.scanPartialHint')}
                      </div>
                    )}
                    {scanTriggeredVerify && (
                      <div style={{ marginTop: 6, color: 'var(--warn)', lineHeight: 1.5 }}>
                        <div>
                          {showDetails
                            ? scanResult.hint || scanResult.message || t('leadG.s3.scanVerifyFallbackPro')
                            : t('leadG.s3.scanVerifySimpleHint')}
                        </div>
                        <div style={{ marginTop: 6 }}>
                          <Button size="sm" onClick={() => navigate('/accounts')}>
                            {t('leadG.common.goAccountsSecurityVerify')}
                          </Button>
                        </div>
                      </div>
                    )}
                  </div>
                )}

                {/* 线索队列检视与筛选（聚焦人工挑客） */}
                <Card
                  title={
                    showDetails
                      ? t('leadG.s3.poolTitlePro', {
                          count: filteredItems.length,
                          totalPart: itemsTotal > allItems.length ? t('leadG.s3.poolTotalPart', { total: itemsTotal }) : '',
                        })
                      : t('leadG.s3.poolTitleSimple', { count: filteredItems.length })
                  }
                  subtitle={showDetails ? t('leadG.s3.poolSubPro') : undefined}
                  actions={
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Button size="sm" disabled={filteredItems.length === 0} onClick={handleExportCsv}>
                        {showDetails ? t('leadG.s3.exportCsvPro') : t('leadG.s3.exportCsvSimple')}
                      </Button>
                      <div className="growth-view-switch" role="group" aria-label={t('leadG.common.viewSwitchAria')}>
                        <button
                          type="button"
                          className={'growth-view-btn' + (viewMode === 'grouped' ? ' on' : '')}
                          onClick={() => setViewMode('grouped')}
                        >
                          {showDetails ? t('leadG.common.viewByVideoPro') : t('leadG.common.viewByVideoSimple')}
                        </button>
                        <button
                          type="button"
                          className={'growth-view-btn' + (viewMode === 'list' ? ' on' : '')}
                          onClick={() => setViewMode('list')}
                        >
                          {showDetails ? t('leadG.common.viewListPro') : t('leadG.common.viewListSimple')}
                        </button>
                      </div>
                    </div>
                  }
                >
                  <Stack gap={12}>
                    {/* 高意向 / 推荐私信快捷筛选胶囊（仅管理员专业视图展示） */}
                    {showDetails && (
                      <div className="growth-quick-pills">
                        <button
                          type="button"
                          className={'growth-quick-pill' + (onlyHighScoreLeads ? ' on' : '')}
                          onClick={() => setOnlyHighScoreLeads((v) => !v)}
                        >
                          {t('leadG.s3.quickHighRel', { n: stats.highIntent })}
                        </button>
                        <button
                          type="button"
                          className={'growth-quick-pill is-dm' + (onlyReplyAndDm ? ' on' : '')}
                          onClick={() => setOnlyReplyAndDm((v) => !v)}
                        >
                          {t('leadG.s3.quickReplyDm', { n: replyAndDmCount })}
                        </button>
                        {(onlyHighScoreLeads ||
                          onlyReplyAndDm ||
                          intentTagFilter !== 'all' ||
                          ipFilter !== 'all' ||
                          statusFilter !== 'all' ||
                          searchQuery.trim() !== '') && (
                          <Button
                            size="sm"
                            kind="ghost"
                            onClick={() => {
                              setOnlyHighScoreLeads(false)
                              setOnlyReplyAndDm(false)
                              setIntentTagFilter('all')
                              setIpFilter('all')
                              setStatusFilter('all')
                              setSearchQuery('')
                            }}
                          >
                            {t('leadG.s3.clearAllFilters')}
                          </Button>
                        )}
                      </div>
                    )}

                    {/* 状态胶囊 + 多维筛选栏 */}
                    <div className="growth-filter-bar">
                      <div className="hstack" style={{ gap: 6, flex: '1 1 360px', flexWrap: 'wrap' }}>
                        {activeFilterTabs.map((tab) => {
                          const active = statusFilter === tab.key
                          return (
                            <button
                              key={tab.key}
                              type="button"
                              className={'btn btn-sm ' + (active ? 'btn-primary' : 'btn-default')}
                              onClick={() => setStatusFilter(tab.key)}
                            >
                              {tab.label} ({stats.counts[tab.key]})
                            </button>
                          )
                        })}
                      </div>

                      <div className="hstack" style={{ gap: 8, flex: '1 1 320px', justifyContent: 'flex-end', flexWrap: 'wrap' }}>
                        {showDetails && (
                          <div style={{ minWidth: 140, flex: '0 1 175px' }}>
                            <Select
                              value={intentTagFilter}
                              onChange={setIntentTagFilter}
                              options={intentTagFilterOptions}
                            />
                          </div>
                        )}
                        {(showDetails || ipCounts.length > 0) && (
                          <div style={{ minWidth: 132, flex: '0 1 165px' }}>
                            <Select value={ipFilter} onChange={setIpFilter} options={ipFilterOptions} />
                          </div>
                        )}
                        <div style={{ minWidth: 170, flex: '1 1 180px', maxWidth: 250 }}>
                          <Input
                            value={searchQuery}
                            onChange={setSearchQuery}
                            placeholder={showDetails ? t('leadG.s3.searchPhPro') : t('leadG.s3.searchPhSimple')}
                          />
                        </div>
                      </div>
                    </div>

                    {/* 选中线索与直达第 4 步快捷条 */}
                    {filteredItems.length > 0 && (
                      <div
                        className="hstack"
                        style={{
                          padding: '8px 12px',
                          borderRadius: 8,
                          background: 'var(--bg3)',
                          border: '1px solid var(--line)',
                          justifyContent: 'space-between',
                          fontSize: 12,
                          flexWrap: 'wrap',
                          gap: 8,
                        }}
                      >
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <span>
                            {showDetails
                              ? t('leadG.s3.pickedPro', { n: selectedLeadCount })
                              : t('leadG.s3.pickedSimple', { n: selectedLeadCount })}
                            {selectedLeadCount === 0
                              ? showDetails
                                ? t('leadG.s3.pickedDefaultPro')
                                : t('leadG.s3.pickedDefaultSimple')
                              : ''}
                          </span>
                          <Button size="sm" kind="ghost" onClick={selectCurrentPageLeads}>
                            {t('leadG.s3.selectPageBtn', { n: pagedFilteredItems.length })}
                          </Button>
                          {selectedLeadCount > 0 && (
                            <Button size="sm" kind="ghost" onClick={clearLeadSelection}>
                              {t('leadG.s3.clearPickedBtn')}
                            </Button>
                          )}
                        </div>
                        <Button
                          size="sm"
                          kind="primary"
                          disabled={allItems.length === 0}
                          onClick={() => handleStepChange('reply')}
                        >
                          {showDetails ? t('leadG.s3.goStep4Pro') : t('leadG.s3.goStep4Simple')}
                        </Button>
                      </div>
                    )}

                    <LeadQueueList mode="inspect" ctx={ctx} />
                  </Stack>
                </Card>

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={
                    showDetails
                      ? t('leadG.s3.footerPendingPro')
                      : t('leadG.s3.footerPendingSimple')
                  }
                  readyHint={
                    showDetails
                      ? t('leadG.s3.footerReadyPro', { n: allItems.length })
                      : t('leadG.s3.footerReadySimple', { n: allItems.length })
                  }
                />
              </>
  )
}
