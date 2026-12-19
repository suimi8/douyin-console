import { Badge, Button, ErrorBox, StatTile, fmtNum } from '../../components/ui'
import { t, useLang } from '../../i18n'
import type { LeadGrowthController } from './useLeadGrowthController'

export function LeadHeaderActions({ ctx }: { ctx: LeadGrowthController }) {
  useLang()
  const {
    activeAccount, campaignsQ, handleOneClickRideHailingPlan, itemsQ, planBusy,
    refreshAll, showDetails,
  } = ctx
  return (
    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
      {activeAccount ? (
        <Badge tone="info">{t('leadG.header.curAccount', { name: activeAccount.label || activeAccount.account_id })}</Badge>
      ) : (
        <Badge tone="warn">{t('leadG.header.noAccount')}</Badge>
      )}
      <Button size="sm" onClick={refreshAll} busy={itemsQ.loading || campaignsQ.loading}>
        🔄 {showDetails ? t('leadG.common.refreshData') : t('leadG.common.refresh')}
      </Button>
      <Button size="sm" kind="primary" onClick={() => void handleOneClickRideHailingPlan()} busy={planBusy}>
        {showDetails ? t('leadG.header.oneClickPro') : t('leadG.header.oneClickSimple')}
      </Button>
    </div>
  )
}

export function LeadGrowthHeader({ ctx }: { ctx: LeadGrowthController }) {
  useLang()
  const {
    accountId, campaignsQ, clearAllErrors, dailyRemaining, discoverVideosAction,
    draftAction, embedded, funnelQ, gates, handleOneClickRideHailingPlan,
    heroToneClass, hookAction, isAdmin, isGlobalCommentReady, isLiveReady,
    isTestMode, itemsQ, loadMoreItemsAction, loadPresetLibrary, navigate,
    notice, planBusy, publishAction, quota, refreshAll,
    saveCampaignAction, scanAction, setNotice, showDetails, simplePendingReplyCount,
    simpleVideoCount, stats, statusAction, switchRunMode, syncImAction,
    toggleGlobalAllowWrite,
  } = ctx
  return (
    <>
        {/* 管理员：单行紧凑模式切换栏（≤56px，合并原插件头与演练大框）；普通用户：极简一行指标与发布模式切换胶囊 */}
        {showDetails ? (
          <div
            className={`mode-switch-hero ${heroToneClass}`}
            role="region"
            aria-label={t('leadG.header.modeRegionAria')}
            style={{
              padding: '7px 12px',
              minHeight: 44,
              display: 'flex',
              flexDirection: 'row',
              alignItems: 'center',
              justifyContent: 'space-between',
              flexWrap: 'wrap',
              gap: '6px 10px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', minWidth: 0 }}>
              <div className="mode-pill-switch" role="group" aria-label={t('leadG.header.modeGroupAria')}>
                <button
                  type="button"
                  className={'mode-pill-btn' + (isTestMode ? ' active-test' : '')}
                  disabled={switchRunMode.busy || saveCampaignAction.busy}
                  onClick={() => {
                    if (!isTestMode || (isAdmin && isGlobalCommentReady)) void switchRunMode.run(true)
                  }}
                >
                  {t('leadG.header.modeTestBtn')}
                </button>
                <button
                  type="button"
                  className={'mode-pill-btn' + (!isTestMode ? ' active-live' : '')}
                  disabled={switchRunMode.busy || saveCampaignAction.busy}
                  onClick={() => {
                    if (isTestMode || (isAdmin && !isGlobalCommentReady)) void switchRunMode.run(false)
                  }}
                >
                  {t('leadG.header.modeLiveBtn')}
                </button>
              </div>
              <Badge tone={isTestMode ? 'warn' : isLiveReady ? 'bad' : 'warn'}>
                {isTestMode
                  ? t('leadG.header.badgeDryRun')
                  : isLiveReady
                    ? t('leadG.header.badgeLiveReady')
                    : !gates.allow_write
                      ? t('leadG.header.badgeWriteOff')
                      : t('leadG.header.badgeCommentOff')}
              </Badge>
              {isAdmin && (
                <Button
                  size="sm"
                  kind={isGlobalCommentReady ? 'ghost' : 'primary'}
                  busy={toggleGlobalAllowWrite.busy}
                  onClick={() => void toggleGlobalAllowWrite.run(!isGlobalCommentReady)}
                  title={
                    isGlobalCommentReady
                      ? t('leadG.header.lockGateTitle')
                      : t('leadG.header.unlockGateTitle')
                  }
                >
                  {isGlobalCommentReady ? t('leadG.header.lockGateBtn') : t('leadG.header.unlockGateBtn')}
                </Button>
              )}
            </div>

            {embedded && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" onClick={refreshAll} busy={itemsQ.loading || campaignsQ.loading}>
                  🔄 {t('leadG.common.refresh')}
                </Button>
                <Button size="sm" kind="primary" onClick={() => void handleOneClickRideHailingPlan()} busy={planBusy}>
                  {t('leadG.header.oneClickPro')}
                </Button>
              </div>
            )}
          </div>
        ) : (
          <div className="simple-kpi-strip" role="region" aria-label={t('leadG.header.simpleStripAria')}>
            <div className="simple-kpi-items">
              <span className="simple-kpi-item">
                {t('leadG.header.kpiVideos')}<strong>{fmtNum(simpleVideoCount)}</strong>
              </span>
              <span className="simple-kpi-item">
                {t('leadG.header.kpiHighIntent')}<strong>{fmtNum(stats.highIntent)}</strong>
              </span>
              <span className="simple-kpi-item">
                {t('leadG.header.kpiPendingReply')}<strong>{fmtNum(simplePendingReplyCount)}</strong>
              </span>
              <span className="simple-kpi-item">
                {t('leadG.header.kpiReplied')}<strong>{fmtNum(stats.replied)}</strong>
              </span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <button
                type="button"
                className={'mode-pill-btn ' + (isTestMode ? 'active-test' : isLiveReady ? 'active-live' : 'active-test')}
                disabled={switchRunMode.busy || saveCampaignAction.busy}
                title={isTestMode ? t('leadG.header.simpleModeToLive') : t('leadG.header.simpleModeToTest')}
                onClick={() => {
                  if (isTestMode) {
                    void switchRunMode.run(false)
                  } else if (isAdmin && !isGlobalCommentReady) {
                    void switchRunMode.run(false)
                  } else {
                    void switchRunMode.run(true)
                  }
                }}
              >
                {isTestMode
                  ? t('leadG.header.simpleModeTest')
                  : isLiveReady
                    ? t('leadG.header.simpleModeLive')
                    : t('leadG.header.simpleModePendingAdmin')}
              </button>
              {embedded && (
                <Button size="sm" kind="primary" onClick={() => void handleOneClickRideHailingPlan()} busy={planBusy}>
                  {t('leadG.header.oneClickSimple')}
                </Button>
              )}
            </div>
          </div>
        )}

        {!accountId && (
          <div className="growth-risk-box warn">
            <div className="hstack" style={{ justifyContent: 'space-between' }}>
              <span className="growth-risk-title">{t('leadG.header.needAccountWarn')}</span>
              <Button size="sm" onClick={() => navigate('/accounts')}>
                {t('leadG.common.goAccounts')}
              </Button>
            </div>
          </div>
        )}

        {notice && (
          <div
            className="card"
            style={{
              padding: '10px 14px',
              borderColor:
                notice.tone === 'ok'
                  ? 'var(--ok-line)'
                  : notice.tone === 'warn'
                    ? 'var(--warn-line)'
                    : 'var(--info-line)',
              background:
                notice.tone === 'ok'
                  ? 'var(--ok-bg)'
                  : notice.tone === 'warn'
                    ? 'var(--warn-bg)'
                    : 'var(--info-bg)',
            }}
          >
            <div className="hstack" style={{ justifyContent: 'space-between' }}>
              <span style={{ fontSize: 13, fontWeight: 500 }}>{notice.text}</span>
              <Button size="sm" kind="ghost" onClick={() => setNotice(null)}>
                {t('leadG.common.close')}
              </Button>
            </div>
          </div>
        )}

        <ErrorBox
          error={
            campaignsQ.error ||
            itemsQ.error ||
            funnelQ.error ||
            saveCampaignAction.error ||
            switchRunMode.error ||
            toggleGlobalAllowWrite.error ||
            loadPresetLibrary.error ||
            discoverVideosAction.error ||
            scanAction.error ||
            loadMoreItemsAction.error ||
            draftAction.error ||
            publishAction.error ||
            statusAction.error ||
            hookAction.error ||
            syncImAction.error
          }
          onRetry={refreshAll}
          onClose={clearAllErrors}
        />

        {/* 顶部 5 项核心指标 KPI（紧凑 5 列行，仅管理员专业视图展示；普通用户已由上方 .simple-kpi-strip 承载） */}
        {showDetails && (
          <div className="grid equal-5" style={{ gap: 8 }}>
            <StatTile label={t('leadG.header.statPool')} value={fmtNum(stats.total)} hint={t('leadG.header.statPoolHint')} />
            <StatTile label={t('leadG.header.statHighIntent')} value={fmtNum(stats.highIntent)} hint={t('leadG.header.statHighIntentHint')} />
            <StatTile label={t('leadG.header.statReplied')} value={fmtNum(stats.replied)} hint={t('leadG.header.statRepliedHint')} />
            <StatTile
              label={t('leadG.header.statDmInbound')}
              value={fmtNum(stats.dmInbound)}
              hint={t('leadG.header.statDmInboundHint', { n: fmtNum(stats.converted) })}
            />
            <StatTile
              label={t('leadG.header.statQuota')}
              value={`${quota.hourly_used}/${quota.hourly_limit} · ${quota.daily_used}/${quota.daily_limit}`}
              hint={t('leadG.header.statQuotaHint', { n: dailyRemaining })}
            />
          </div>
        )}
    </>
  )
}
