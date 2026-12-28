import { Badge, Button, Card, Input, Select, Stack, Textarea } from '../../components/ui'
import { StepStageBanner, StepWizardFooter } from '../../components/StepWizard'
import { t, useLang } from '../../i18n'
import type { RadarStep } from './types'
import type { LeadGrowthController } from './useLeadGrowthController'

export function Step1TaskConfig({ ctx }: { ctx: LeadGrowthController }) {
  useLang()
  const {
    accountId, activeAccount, activeCampaign, activePresetId, activeStep,
    applyPresetConfig, campaignName, campaigns, dailyRemaining, excludeText,
    gates, handleOneClickRideHailingPlan, handleStepChange, hookCity, keywordsList,
    keywordsText, loadPresetLibrary, navigate, planBusy, presets,
    priorityKeywords, quota, ridePreset, riskConfig, saveCampaignAction,
    selectedCampaignId, setCampaignName, setExcludeText, setHookCity, setKeywordsText,
    setNewModalName, setNewModalOpen, setSelectedCampaignId, setSelectedPresetId, setShowAllKwChips,
    setSourceLiveDanmaku, setSourceSearchComments, setSourceVideoComments, setTargetAwemesText, setTargetRoomsText,
    showAllKwChips, showDetails, sourceLiveDanmaku, sourceSearchComments, sourceVideoComments,
    targetAwemesList, targetAwemesText, targetRoomsText, togglePriorityKeyword, visibleKeywordsPreview,
    wizardSteps,
  } = ctx
  return (
              <>
                {showDetails ? (
                  <>
                    <StepStageBanner
                      stepNumber={1}
                      title={t('leadG.s1.bannerTitle')}
                      subtitle={t('leadG.s1.bannerSub')}
                      actions={
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          <Button size="sm" onClick={() => void loadPresetLibrary.run()} busy={loadPresetLibrary.busy}>
                            {t('leadG.s1.load40KwBtn')}
                          </Button>
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => void saveCampaignAction.run()}
                            busy={saveCampaignAction.busy}
                          >
                            {t('leadG.s1.saveTaskBtn')}
                          </Button>
                        </div>
                      }
                    />

                    <div className="growth-split">
                      {/* 左侧：任务准备度与安全配额概览 */}
                      <div className="growth-rail">
                        <Card title={t('leadG.s1.checkTitle')} subtitle={t('leadG.s1.checkSub')}>
                          <Stack gap={8}>
                            <div className="growth-quota-cell" style={{ gap: 6 }}>
                              <div className="hstack" style={{ justifyContent: 'space-between', gap: 8 }}>
                                <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                                  {accountId ? t('leadG.s1.chk1Ok') : t('leadG.s1.chk1Wait')}
                                </span>
                                {!accountId && (
                                  <Button size="sm" onClick={() => navigate('/accounts')}>
                                    {t('leadG.common.goAccountsShort')}
                                  </Button>
                                )}
                              </div>
                              <span className="hint">
                                {activeAccount ? activeAccount.label || activeAccount.account_id : t('leadG.s1.chk1Hint')}
                              </span>
                            </div>

                            <div className="growth-quota-cell" style={{ gap: 6 }}>
                              <div className="hstack" style={{ justifyContent: 'space-between', gap: 8 }}>
                                <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                                  {selectedCampaignId || campaigns.length > 0
                                    ? t('leadG.s1.chk2Ok')
                                    : t('leadG.s1.chk2Wait')}
                                </span>
                                {!selectedCampaignId && campaigns.length === 0 && (
                                  <Button
                                    size="sm"
                                    kind="primary"
                                    onClick={() => void saveCampaignAction.run({ createNew: true })}
                                    busy={saveCampaignAction.busy}
                                  >
                                    {t('leadG.s1.saveNowBtn')}
                                  </Button>
                                )}
                              </div>
                              <span className="hint">
                                {activeCampaign?.name ||
                                  (campaigns.length > 0
                                    ? t('leadG.s1.savedCampCount', { n: campaigns.length })
                                    : t('leadG.s1.chk2Hint'))}
                              </span>
                            </div>

                            <div className="growth-quota-cell" style={{ gap: 6 }}>
                              <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                                {keywordsList.length > 0 || targetAwemesList.length > 0
                                  ? t('leadG.s1.chk3Ok')
                                  : t('leadG.s1.chk3Wait')}
                              </span>
                              <span className="hint">
                                {t('leadG.s1.chk3Hint', { kw: keywordsList.length, links: targetAwemesList.length })}
                              </span>
                            </div>
                          </Stack>
                        </Card>

                        {/* 🛡️ 防封配额监控（冷静、客观、无报警感） */}
                        <Card
                          title={t('leadG.s1.quotaTitle')}
                          subtitle={t('leadG.s1.quotaSub')}
                        >
                          <div className="growth-quota-grid">
                            <div className="growth-quota-cell">
                              <span className="growth-quota-lb">{t('leadG.s1.publishChan')}</span>
                              <div style={{ marginTop: 2 }}>
                                <Badge tone={gates.comment_publish_ready ? 'ok' : 'neutral'}>
                                  {gates.comment_publish_ready ? t('leadG.s1.chanReady') : t('leadG.s1.chanPending')}
                                </Badge>
                              </div>
                            </div>
                            <div className="growth-quota-cell">
                              <span className="growth-quota-lb">{t('leadG.s1.maxPerVideo')}</span>
                              <span className="growth-quota-val">{t('leadG.s1.countItems', { n: riskConfig.max_per_video })}</span>
                            </div>
                            <div className="growth-quota-cell">
                              <span className="growth-quota-lb">{t('leadG.s1.hourlyRemain')}</span>
                              <span className="growth-quota-val">
                                {Math.max(0, quota.hourly_limit - quota.hourly_used)} / {quota.hourly_limit}
                              </span>
                            </div>
                            <div className="growth-quota-cell">
                              <span className="growth-quota-lb">{t('leadG.s1.dailyRemain')}</span>
                              <span className="growth-quota-val">
                                {dailyRemaining} / {quota.daily_limit}
                              </span>
                            </div>
                            <div className="growth-quota-cell span-2">
                              <span className="growth-quota-lb">{t('leadG.s1.randInterval')}</span>
                              <span className="growth-quota-val">
                                {t('growthUi.common.secondsRange', { min: riskConfig.min_interval_s, max: riskConfig.max_interval_s })}
                              </span>
                            </div>
                          </div>

                          <details className="growth-boundary-details">
                            <summary>{t('leadG.s1.boundarySummary')}</summary>
                            <div className="growth-boundary-body">
                              <div>
                                <strong style={{ color: 'var(--fg)' }}>{t('leadG.s1.boundary1Title')}</strong>
                                {t('leadG.s1.boundary1Tail', { note: gates.comment_digg_note })}
                              </div>
                              <div>
                                <strong style={{ color: 'var(--fg)' }}>{t('leadG.s1.boundary2Title')}</strong>
                                {t('leadG.s1.boundary2Body')}
                              </div>
                            </div>
                          </details>
                        </Card>
                      </div>

                      {/* 右侧：主任务编辑与行业 40 词库 */}
                      <div className="growth-main">
                        <Card
                          title={t('leadG.s1.editorTitle')}
                          subtitle={t('leadG.s1.editorSub')}
                        >
                          <Stack gap={12}>
                            <div className="form-grid">
                              <div className="field">
                                <span className="field-lb">{t('leadG.s1.curCampLb')}</span>
                                <div className="hstack" style={{ gap: 6, flexWrap: 'nowrap' }}>
                                  <div style={{ flex: 1, minWidth: 0 }}>
                                    <Select
                                      value={selectedCampaignId}
                                      onChange={setSelectedCampaignId}
                                      options={
                                        campaigns.length
                                          ? campaigns.map((c) => ({ value: c.id, label: c.name }))
                                          : [{ value: '', label: t('leadG.s1.noCampOpt') }]
                                      }
                                    />
                                  </div>
                                  <Button
                                    size="sm"
                                    onClick={() => {
                                      setNewModalName(campaignName || t('leadG.preset.defaultRideTask'))
                                      setNewModalOpen(true)
                                    }}
                                  >
                                    {t('leadG.common.create')}
                                  </Button>
                                  <Button
                                    size="sm"
                                    kind="primary"
                                    onClick={() => void saveCampaignAction.run()}
                                    busy={saveCampaignAction.busy}
                                  >
                                    {t('leadG.s1.saveTaskPlain')}
                                  </Button>
                                </div>
                              </div>

                              <div className="field">
                                <span className="field-lb">{t('leadG.modal.taskNameLb')}</span>
                                <Input
                                  value={campaignName}
                                  onChange={setCampaignName}
                                  placeholder={t('leadG.s1.campNamePh')}
                                />
                              </div>
                            </div>

                            <div className="field">
                              <div className="hstack" style={{ justifyContent: 'space-between' }}>
                                <span className="field-lb">{t('leadG.s1.kwLbPro')}</span>
                                <Badge tone={keywordsList.length >= 35 ? 'ok' : 'info'}>
                                  {t('leadG.s1.kwBadgePro', { n: keywordsList.length })}
                                </Badge>
                              </div>
                              <Textarea
                                rows={4}
                                value={keywordsText}
                                onChange={setKeywordsText}
                                placeholder={t('leadG.s1.kwPhPro')}
                              />
                              {keywordsList.length > 0 && (
                                <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 4 }}>
                                  <div className="growth-kw-chips">
                                    {visibleKeywordsPreview.map((kw) => {
                                      const isPriority = priorityKeywords.includes(kw)
                                      return (
                                        <button
                                          key={kw}
                                          type="button"
                                          className={'growth-kw-chip' + (isPriority ? ' active' : '')}
                                          onClick={() => togglePriorityKeyword(kw)}
                                          title={
                                            isPriority
                                              ? t('leadG.s1.kwChipRemoveTitle')
                                              : t('leadG.s1.kwChipAddTitle')
                                          }
                                        >
                                          {isPriority ? `✓ ${kw}` : kw}
                                        </button>
                                      )
                                    })}
                                  </div>
                                  {keywordsList.length > 14 && (
                                    <button
                                      type="button"
                                      className="btn btn-ghost btn-sm"
                                      style={{ alignSelf: 'flex-start' }}
                                      onClick={() => setShowAllKwChips((v) => !v)}
                                    >
                                      {showAllKwChips ? t('leadG.s1.collapseKw') : t('leadG.s1.expandKw', { n: keywordsList.length })}
                                    </button>
                                  )}
                                </div>
                              )}
                            </div>

                            <div className="field">
                              <span className="field-lb">{t('leadG.s1.excludeLb')}</span>
                              <Input
                                value={excludeText}
                                onChange={setExcludeText}
                                placeholder={t('leadG.s1.excludePh')}
                              />
                            </div>

                            <div className="form-grid">
                              <div className="field">
                                <span className="field-lb">{t('leadG.s1.awemesLb')}</span>
                                <Textarea
                                  rows={2}
                                  value={targetAwemesText}
                                  onChange={setTargetAwemesText}
                                  placeholder={t('leadG.s1.awemesPh')}
                                />
                              </div>
                              <div className="field">
                                <span className="field-lb">{t('leadG.s1.roomsLb')}</span>
                                <Textarea
                                  rows={2}
                                  value={targetRoomsText}
                                  onChange={setTargetRoomsText}
                                  placeholder={t('leadG.s1.roomsPh')}
                                />
                              </div>
                            </div>

                            <div className="field">
                              <span className="field-lb">{t('leadG.s1.sourcesLb')}</span>
                              <div className="hstack" style={{ gap: 16, flexWrap: 'wrap' }}>
                                <label className="hstack" style={{ cursor: 'pointer', fontSize: 13 }}>
                                  <input
                                    type="checkbox"
                                    checked={sourceSearchComments}
                                    onChange={(e) => setSourceSearchComments(e.target.checked)}
                                  />
                                  <span>{t('leadG.s1.srcSearch')}</span>
                                </label>
                                <label className="hstack" style={{ cursor: 'pointer', fontSize: 13 }}>
                                  <input
                                    type="checkbox"
                                    checked={sourceVideoComments}
                                    onChange={(e) => setSourceVideoComments(e.target.checked)}
                                  />
                                  <span>{t('leadG.s1.srcTarget')}</span>
                                </label>
                                <label className="hstack" style={{ cursor: 'pointer', fontSize: 13 }}>
                                  <input
                                    type="checkbox"
                                    checked={sourceLiveDanmaku}
                                    onChange={(e) => setSourceLiveDanmaku(e.target.checked)}
                                  />
                                  <span>{t('leadG.s1.srcLive')}</span>
                                </label>
                              </div>
                            </div>
                          </Stack>
                        </Card>
                      </div>
                    </div>
                  </>
                ) : (
                  <>
                    <Card
                      title={t('leadG.s1.simpleCardTitle')}
                      actions={
                        <Button size="sm" onClick={() => void handleOneClickRideHailingPlan()} busy={planBusy}>
                          {t('leadG.header.oneClickSimple')}
                        </Button>
                      }
                    >
                      <Stack gap={14}>
                        <div className="form-grid">
                          <div className="field">
                            <span className="field-lb">{t('leadG.s1.presetLb')}</span>
                            <div className="hstack" style={{ gap: 6, flexWrap: 'nowrap' }}>
                              <div style={{ flex: 1, minWidth: 0 }}>
                                <Select
                                  value={activePresetId}
                                  onChange={(val) => {
                                    setSelectedPresetId(val)
                                    const picked = presets.find((p) => p.id === val)
                                    if (picked) applyPresetConfig(picked)
                                  }}
                                  options={presets.map((p) => ({ value: p.id, label: p.name }))}
                                />
                              </div>
                              <Button
                                size="sm"
                                onClick={() => {
                                  const picked = presets.find((p) => p.id === activePresetId) ?? ridePreset
                                  if (picked) applyPresetConfig(picked)
                                }}
                              >
                                {t('leadG.s1.applyPresetBtn')}
                              </Button>
                            </div>
                          </div>

                          <div className="field">
                            <span className="field-lb">{t('leadG.s1.cityOptLb')}</span>
                            <Input
                              value={hookCity}
                              onChange={setHookCity}
                              placeholder={t('leadG.s1.cityPh')}
                            />
                          </div>
                        </div>

                        {campaigns.length > 0 && (
                          <div className="form-grid">
                            <div className="field">
                              <span className="field-lb">{t('leadG.s1.curTaskLb')}</span>
                              <div className="hstack" style={{ gap: 6, flexWrap: 'nowrap' }}>
                                <div style={{ flex: 1, minWidth: 0 }}>
                                  <Select
                                    value={selectedCampaignId}
                                    onChange={setSelectedCampaignId}
                                    options={campaigns.map((c) => ({ value: c.id, label: c.name }))}
                                  />
                                </div>
                                <Button
                                  size="sm"
                                  onClick={() => {
                                    setNewModalName(campaignName || t('leadG.preset.defaultNewTask'))
                                    setNewModalOpen(true)
                                  }}
                                >
                                  {t('leadG.common.create')}
                                </Button>
                              </div>
                            </div>
                            <div className="field">
                              <span className="field-lb">{t('leadG.modal.taskNameLb')}</span>
                              <Input
                                value={campaignName}
                                onChange={setCampaignName}
                                placeholder={t('leadG.s1.campNamePh')}
                              />
                            </div>
                          </div>
                        )}

                        <div className="field">
                          <div className="hstack" style={{ justifyContent: 'space-between' }}>
                            <span className="field-lb">{t('leadG.s1.kwLbSimple')}</span>
                            <Badge tone={keywordsList.length > 0 ? 'ok' : 'warn'}>
                              {t('leadG.s1.kwBadgeSimple', { n: keywordsList.length })}
                            </Badge>
                          </div>
                          <Textarea
                            rows={4}
                            value={keywordsText}
                            onChange={setKeywordsText}
                            placeholder={t('leadG.s1.kwPhSimple')}
                          />
                        </div>

                        <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' }}>
                          <Button
                            kind="primary"
                            busy={saveCampaignAction.busy}
                            disabled={keywordsList.length === 0 && targetAwemesList.length === 0}
                            onClick={async () => {
                              const saved = await saveCampaignAction.run()
                              if (saved && accountId) {
                                handleStepChange('videos')
                              }
                            }}
                          >
                            {t('leadG.s1.saveAndFindBtn')}
                          </Button>
                        </div>
                      </Stack>
                    </Card>
                  </>
                )}

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={
                    showDetails
                      ? t('leadG.wiz.s1LockPro')
                      : t('leadG.s1.footerPendingSimple')
                  }
                  readyHint={
                    showDetails
                      ? t('leadG.s1.footerReadyPro')
                      : t('leadG.s1.footerReadySimple')
                  }
                />
              </>
  )
}
