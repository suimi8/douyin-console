import { LeadQueueList } from './LeadQueueList'
import { Badge, Button, Card, Input, Stack, Textarea, Toggle } from '../../components/ui'
import { StepStageBanner, StepWizardFooter } from '../../components/StepWizard'
import { t, useLang } from '../../i18n'
import { getTopicTemplateVars, getTopicTokens } from './constants'
import { copyText } from './helpers'
import type { RadarStep } from './types'
import type { LeadGrowthController } from './useLeadGrowthController'

export function Step4ReplyPublish({ ctx }: { ctx: LeadGrowthController }) {
  const [lang] = useLang()
  const topicTemplateVars = getTopicTemplateVars(lang)
  const topicTok = getTopicTokens(lang)
  const {
    activeFilterTabs, activeStep, batchCommentVideos, batchSendReport, batchTargetLeads,
    commentTopic, dailyLimitInput, dailyRemaining, draftAction, fillSampleTopicScripts,
    filteredItems, gates, handleStepChange, hookAction, hookBio,
    hookCity, hookContactGuide, hookHighlights, hookImWelcome, hookPinnedComment,
    hooksRiskRef, hooksRiskTab, hourlyLimitInput, imPersonaText, insertTemplatePlaceholder,
    isGlobalCommentReady, isTestMode, maxIntervalInput, maxPerVideoInput, minIntervalInput,
    navigate, openAntiBanPanel, openBatchCommentModal, persona, publishAction,
    replyMode, riskConfig, runDraftSafely, saveCampaignAction, scriptTemplatesList,
    scriptTemplatesText, searchQuery, selectedVideoCount, selectedVideosList, setBatchCommentOpen,
    setBatchSendReport, setCommentTopic, setDailyLimitInput, setHookBio, setHookCity,
    setHookContactGuide, setHookHighlights, setHookImWelcome, setHookPinnedComment, setHooksRiskTab,
    setHourlyLimitInput, setImPersonaText, setMaxIntervalInput, setMaxPerVideoInput, setMinIntervalInput,
    setPersona, setReplyMode, setRiskConfig, setScriptTemplatesText, setSearchQuery,
    setShowHooksRiskPanel, setStatusFilter, setViewMode, showDetails, showHooksRiskPanel,
    stats, statusFilter, syncImAction, viewMode, wizardSteps,
  } = ctx
  return (
              <>
                {showDetails ? (
                  <>
                    <StepStageBanner
                      stepNumber={4}
                      title={t('leadG.s4.bannerTitle')}
                      subtitle={t('leadG.s4.bannerSub')}
                      actions={
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          {selectedVideoCount > 0 && (
                            <Button size="sm" onClick={() => openBatchCommentModal(selectedVideosList)}>
                              {t('leadG.s4.batchCommentShort', { n: selectedVideoCount })}
                            </Button>
                          )}
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => void saveCampaignAction.run()}
                            busy={saveCampaignAction.busy}
                          >
                            {t('leadG.s4.saveTopicRiskBtn')}
                          </Button>
                        </div>
                      }
                    />

                    {/* Panel 0: 评论主题与话术模式 */}
                    <Card
                      title={
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <span>{t('leadG.s4.topicCardTitle')}</span>
                          {commentTopic.trim() ? (
                            <Badge tone="ok">
                              {t('leadG.s4.topicBadge', {
                                topic: `${commentTopic.trim().slice(0, 26)}${commentTopic.trim().length > 26 ? '…' : ''}`,
                              })}
                            </Badge>
                          ) : (
                            <Badge tone="warn">{t('leadG.s4.topicMissing')}</Badge>
                          )}
                          <Badge tone={replyMode === 'template_batch' ? 'info' : 'neutral'}>
                            {replyMode === 'template_batch'
                              ? t('leadG.s4.modeTplBadge', { n: scriptTemplatesList.length })
                              : t('leadG.modal.aiModeTitle')}
                          </Badge>
                        </div>
                      }
                      subtitle={t('leadG.s4.topicCardSub')}
                      actions={
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => void saveCampaignAction.run()}
                          busy={saveCampaignAction.busy}
                        >
                          {t('leadG.s4.saveTopicScriptBtn')}
                        </Button>
                      }
                    >
                      <div className="growth-topic-panel">
                        <div className="growth-topic-top">
                          <div className="field growth-topic-input-wrap">
                            <span className="field-lb">{t('leadG.s4.coreTopicLb')}</span>
                            <Input
                              value={commentTopic}
                              onChange={setCommentTopic}
                              placeholder={t('leadG.s4.coreTopicPh')}
                            />
                          </div>

                          <div className="field growth-topic-mode-wrap">
                            <span className="field-lb">{t('leadG.s4.replyModeLb')}</span>
                            <div className="growth-mode-switch" role="radiogroup" aria-label={t('leadG.s4.replyModeAria')}>
                              <button
                                type="button"
                                role="radio"
                                aria-checked={replyMode === 'ai_topic'}
                                className={'growth-mode-card' + (replyMode === 'ai_topic' ? ' on' : '')}
                                onClick={() => setReplyMode('ai_topic')}
                              >
                                <span className="growth-mode-card-title">{t('leadG.modal.aiModeTitle')}</span>
                                <span className="growth-mode-card-desc">{t('leadG.s4.aiModeDescLong')}</span>
                              </button>
                              <button
                                type="button"
                                role="radio"
                                aria-checked={replyMode === 'template_batch'}
                                className={'growth-mode-card' + (replyMode === 'template_batch' ? ' on' : '')}
                                onClick={() => setReplyMode('template_batch')}
                              >
                                <span className="growth-mode-card-title">{t('leadG.s4.tplModeTitleLong')}</span>
                                <span className="growth-mode-card-desc">{t('leadG.modal.tplModeDesc')}</span>
                              </button>
                            </div>
                          </div>
                        </div>

                        {replyMode === 'template_batch' ? (
                          <div className="growth-script-box">
                            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                                <span className="field-lb" style={{ margin: 0 }}>
                                  {t('leadG.s4.tplLibLbLong')}
                                </span>
                                <Badge tone={scriptTemplatesList.length > 0 ? 'ok' : 'warn'}>
                                  {t('leadG.s4.tplCountBadge', { n: scriptTemplatesList.length })}
                                </Badge>
                              </div>
                              <Button size="sm" kind="ghost" onClick={fillSampleTopicScripts}>
                                {t('leadG.modal.fillSamples')}
                              </Button>
                            </div>

                            <div className="growth-var-chips" aria-label={t('leadG.s4.varChipsAria')}>
                              <span className="hint" style={{ fontSize: 11.5 }}>{t('leadG.s4.clickInsertVar')}</span>
                              {topicTemplateVars.map((v) => (
                                <button
                                  key={v.token}
                                  type="button"
                                  className="growth-var-chip"
                                  title={t('leadG.s4.insertVarTitle', { token: v.token, desc: v.desc })}
                                  onClick={() => insertTemplatePlaceholder(v.token)}
                                >
                                  + {v.token}
                                </button>
                              ))}
                            </div>

                            <Textarea
                              rows={4}
                              value={scriptTemplatesText}
                              onChange={setScriptTemplatesText}
                              placeholder={t('leadG.s4.tplPhFull', topicTok)}
                            />
                          </div>
                        ) : (
                          <details className="growth-advanced-details">
                            <summary>
                              <span>{t('leadG.s4.backupTplSummary')}</span>
                              <Badge tone={scriptTemplatesList.length > 0 ? 'info' : 'neutral'}>
                                {t('leadG.s4.savedCount', { n: scriptTemplatesList.length })}
                              </Badge>
                            </summary>
                            <div className="growth-advanced-body">
                              <div className="growth-var-chips">
                                <span className="hint" style={{ fontSize: 11.5 }}>{t('leadG.s4.clickInsertVar')}</span>
                                {topicTemplateVars.map((v) => (
                                  <button
                                    key={v.token}
                                    type="button"
                                    className="growth-var-chip"
                                    title={t('leadG.s4.insertVarTitle', { token: v.token, desc: v.desc })}
                                    onClick={() => insertTemplatePlaceholder(v.token)}
                                  >
                                    + {v.token}
                                  </button>
                                ))}
                                <Button size="sm" kind="ghost" onClick={fillSampleTopicScripts}>
                                  {t('leadG.modal.fillSamples')}
                                </Button>
                              </div>
                              <Textarea
                                rows={3}
                                value={scriptTemplatesText}
                                onChange={setScriptTemplatesText}
                                placeholder={t('leadG.s4.backupTplPh')}
                              />
                            </div>
                          </details>
                        )}

                        <details className="growth-advanced-details">
                          <summary>
                            <span>{t('leadG.s4.personaSummary')}</span>
                            <Badge tone="neutral">{t('leadG.common.charsCount', { n: persona.trim().length })}</Badge>
                          </summary>
                          <div className="growth-advanced-body">
                            <Textarea
                              rows={2}
                              value={persona}
                              onChange={setPersona}
                              placeholder={t('leadG.s4.personaPh')}
                            />
                          </div>
                        </details>
                      </div>
                    </Card>

                    {/* 折叠/切换区：主页钩子 & 五道防封参数（收起时仅展示摘要 + 1 个展开按钮，子标签仅在展开抽屉内呈现） */}
                    <div ref={hooksRiskRef}>
                      <Card
                        title={
                          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                            <span>{t('leadG.s4.hooksRiskTitle')}</span>
                            <Badge tone="neutral">
                              {t('leadG.s4.riskBadgeSummary', {
                                min: riskConfig.min_interval_s,
                                max: riskConfig.max_interval_s,
                                hourly: riskConfig.hourly_limit,
                                daily: riskConfig.daily_limit,
                                perVideo: riskConfig.max_per_video,
                              })}
                            </Badge>
                            <Badge tone={hookBio.trim() ? 'ok' : 'warn'}>
                              {hookBio.trim() ? t('leadG.s4.hooksReady') : t('leadG.s4.hooksPending')}
                            </Badge>
                          </div>
                        }
                        subtitle={t('leadG.s4.hooksRiskSub')}
                        actions={
                          <Button
                            size="sm"
                            kind={showHooksRiskPanel ? 'ghost' : 'default'}
                            onClick={() => setShowHooksRiskPanel((v) => !v)}
                          >
                            {showHooksRiskPanel ? t('leadG.s4.collapseAdv') : t('leadG.s4.expandAdv')}
                          </Button>
                        }
                      >
                        {!showHooksRiskPanel ? (
                          <span className="hint" style={{ fontSize: 12.5 }}>
                            {t('leadG.s4.collapsedHint', {
                              mode: riskConfig.dry_run ? t('leadG.s4.policyDryRun') : t('leadG.s4.policyLive'),
                              city: hookCity || t('leadG.common.unset'),
                            })}
                          </span>
                        ) : (
                          <Stack gap={14}>
                            <div className="growth-view-switch" role="tablist" aria-label={t('leadG.s4.hooksRiskTabAria')} style={{ alignSelf: 'flex-start' }}>
                              <button
                                type="button"
                                role="tab"
                                aria-selected={hooksRiskTab === 'hooks'}
                                className={'growth-view-btn' + (hooksRiskTab === 'hooks' ? ' on' : '')}
                                onClick={() => setHooksRiskTab('hooks')}
                              >
                                {t('leadG.s4.tabHooks')}
                              </button>
                              <button
                                type="button"
                                role="tab"
                                aria-selected={hooksRiskTab === 'risk'}
                                className={'growth-view-btn' + (hooksRiskTab === 'risk' ? ' on' : '')}
                                onClick={() => setHooksRiskTab('risk')}
                              >
                                {t('leadG.s4.tabRisk')}
                              </button>
                            </div>

                            {hooksRiskTab === 'hooks' ? (
                              <Stack gap={12}>
                                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                                  <span className="hint">{t('leadG.s4.hooksIntro')}</span>
                                  <Button size="sm" kind="primary" onClick={() => void hookAction.run()} busy={hookAction.busy}>
                                    {t('leadG.s4.genHooksBtn')}
                                  </Button>
                                </div>

                                <div className="form-grid">
                                  <div className="field">
                                    <span className="field-lb">{t('leadG.s4.hookCityLb')}</span>
                                    <Input value={hookCity} onChange={setHookCity} placeholder={t('leadG.s1.cityPh')} />
                                  </div>
                                  <div className="field">
                                    <span className="field-lb">{t('leadG.s4.hookContactLb')}</span>
                                    <Input
                                      value={hookContactGuide}
                                      onChange={setHookContactGuide}
                                      placeholder={t('leadG.s4.hookContactPh')}
                                    />
                                  </div>
                                </div>

                                <div className="field">
                                  <span className="field-lb">{t('leadG.s4.hookHighlightsLb')}</span>
                                  <Textarea
                                    rows={2}
                                    value={hookHighlights}
                                    onChange={setHookHighlights}
                                    placeholder={t('leadG.s4.hookHighlightsPh')}
                                  />
                                </div>

                                <div className="grid equal-2">
                                  <div className="field">
                                    <div className="hstack" style={{ justifyContent: 'space-between' }}>
                                      <span className="field-lb">{t('leadG.s4.hookBioLb')}</span>
                                      <Button size="sm" kind="ghost" onClick={() => copyText(hookBio)}>
                                        {t('leadG.s4.copyBioBtn')}
                                      </Button>
                                    </div>
                                    <Textarea rows={3} value={hookBio} onChange={setHookBio} />
                                  </div>

                                  <div className="field">
                                    <div className="hstack" style={{ justifyContent: 'space-between' }}>
                                      <span className="field-lb">{t('leadG.s4.hookPinnedLb')}</span>
                                      <Button size="sm" kind="ghost" onClick={() => copyText(hookPinnedComment)}>
                                        {t('leadG.s4.copyPinnedBtn')}
                                      </Button>
                                    </div>
                                    <Textarea rows={3} value={hookPinnedComment} onChange={setHookPinnedComment} />
                                  </div>
                                </div>

                                <div className="grid equal-2">
                                  <div className="field">
                                    <div className="hstack" style={{ justifyContent: 'space-between' }}>
                                      <span className="field-lb">{t('leadG.s4.hookWelcomeLb')}</span>
                                      <Button size="sm" kind="ghost" onClick={() => copyText(hookImWelcome)}>
                                        {t('leadG.s4.copyWelcomeBtn')}
                                      </Button>
                                    </div>
                                    <Textarea rows={3} value={hookImWelcome} onChange={setHookImWelcome} />
                                  </div>

                                  <div className="field">
                                    <span className="field-lb">{t('leadG.s4.imPersonaLb')}</span>
                                    <Textarea rows={3} value={imPersonaText} onChange={setImPersonaText} />
                                  </div>
                                </div>

                                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                                  <Button kind="primary" onClick={() => void syncImAction.run()} busy={syncImAction.busy}>
                                    {t('leadG.s4.syncImBtn')}
                                  </Button>
                                  <div className="hstack" style={{ gap: 6 }}>
                                    <Button size="sm" kind="ghost" onClick={() => handleStepChange('funnel')}>
                                      {t('leadG.s4.viewFunnelBtn')}
                                    </Button>
                                    <Button size="sm" kind="ghost" onClick={() => navigate('/interaction?tab=im')}>
                                      {t('leadG.s4.openImConfigBtn')}
                                    </Button>
                                  </div>
                                </div>
                              </Stack>
                            ) : (
                              <Stack gap={14}>
                                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                                  <span className="hint">{t('leadG.s4.riskIntro')}</span>
                                  <Button
                                    size="sm"
                                    kind="primary"
                                    onClick={() => void saveCampaignAction.run()}
                                    busy={saveCampaignAction.busy}
                                  >
                                    {t('leadG.s4.saveRiskBtn')}
                                  </Button>
                                </div>

                                <div className="form-grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))' }}>
                                  <div className="field">
                                    <span className="field-lb">{t('leadG.s4.minIntLb')}</span>
                                    <Input
                                      type="number"
                                      value={minIntervalInput}
                                      onChange={setMinIntervalInput}
                                      placeholder="25"
                                    />
                                  </div>
                                  <div className="field">
                                    <span className="field-lb">{t('leadG.s4.maxIntLb')}</span>
                                    <Input
                                      type="number"
                                      value={maxIntervalInput}
                                      onChange={setMaxIntervalInput}
                                      placeholder="75"
                                    />
                                  </div>
                                  <div className="field">
                                    <span className="field-lb">{t('leadG.s4.hourlyLimLb')}</span>
                                    <Input
                                      type="number"
                                      value={hourlyLimitInput}
                                      onChange={setHourlyLimitInput}
                                      placeholder="12"
                                    />
                                  </div>
                                  <div className="field">
                                    <span className="field-lb">{t('leadG.s4.dailyLimLb')}</span>
                                    <Input
                                      type="number"
                                      value={dailyLimitInput}
                                      onChange={setDailyLimitInput}
                                      placeholder="50"
                                    />
                                  </div>
                                  <div className="field">
                                    <span className="field-lb">{t('leadG.s4.perVideoLimLb')}</span>
                                    <Input
                                      type="number"
                                      value={maxPerVideoInput}
                                      onChange={setMaxPerVideoInput}
                                      placeholder="3"
                                    />
                                  </div>
                                </div>

                                <Toggle
                                  checked={riskConfig.dry_run}
                                  onChange={(checked) => setRiskConfig((prev) => ({ ...prev, dry_run: checked }))}
                                  danger={!riskConfig.dry_run}
                                  label={t('leadG.s4.dryRunToggleLb')}
                                  hint={t('leadG.s4.dryRunToggleHint')}
                                />

                                <div className="growth-risk-box">
                                  <div className="growth-risk-title">{t('leadG.s4.faqTitle')}</div>

                                  <div className="growth-risk-body">
                                    <strong style={{ color: 'var(--fg)' }}>{t('leadG.s4.faqQ1')}</strong>
                                    <div style={{ marginTop: 2 }}>
                                      {t('leadG.s4.faqA1Pre')}<code>comment/digg</code>{t('leadG.s4.faqA1Mid')}
                                      <code>verify_check</code>{t('leadG.s4.faqA1Post')}
                                    </div>
                                  </div>

                                  <div className="growth-risk-body">
                                    <strong style={{ color: 'var(--fg)' }}>{t('leadG.s4.faqQ2')}</strong>
                                    <div style={{ marginTop: 2 }}>
                                      {t('leadG.s4.faqA2Pre')}
                                      <strong>{t('leadG.s4.faqA2Strong')}</strong>
                                      {t('leadG.s4.faqA2Post')}
                                    </div>
                                  </div>
                                </div>
                              </Stack>
                            )}
                          </Stack>
                        )}
                      </Card>
                    </div>
                  </>
                ) : (
                  <>
                    <Card
                      title={
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <span>{t('leadG.s4.simpleTitle')}</span>
                          <Badge tone="info">{t('leadG.s4.dailyRemainBadge', { n: dailyRemaining })}</Badge>
                        </div>
                      }
                      actions={
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          {selectedVideoCount > 0 && (
                            <Button size="sm" kind="ghost" onClick={() => openBatchCommentModal(selectedVideosList)}>
                              {t('leadG.s4.simpleBatchVidBtn', { n: selectedVideoCount })}
                            </Button>
                          )}
                          <Button size="sm" kind="ghost" onClick={() => void saveCampaignAction.run()} busy={saveCampaignAction.busy}>
                            {t('leadG.s4.saveTopicSimpleBtn')}
                          </Button>
                        </div>
                      }
                    >
                      <Stack gap={12}>
                        <div className="field">
                          <span className="field-lb">{t('leadG.s4.simpleTopicLb')}</span>
                          <Input
                            value={commentTopic}
                            onChange={setCommentTopic}
                            placeholder={t('leadG.s4.simpleTopicPh')}
                          />
                        </div>

                        <div className="growth-mode-switch" role="radiogroup" aria-label={t('leadG.s4.simpleModeAria')}>
                          <button
                            type="button"
                            role="radio"
                            aria-checked={replyMode === 'ai_topic'}
                            className={'growth-mode-card' + (replyMode === 'ai_topic' ? ' on' : '')}
                            onClick={() => setReplyMode('ai_topic')}
                          >
                            <span className="growth-mode-card-title">{t('leadG.s4.simpleAiTitle')}</span>
                            <span className="growth-mode-card-desc">{t('leadG.s4.simpleAiDesc')}</span>
                          </button>
                          <button
                            type="button"
                            role="radio"
                            aria-checked={replyMode === 'template_batch'}
                            className={'growth-mode-card' + (replyMode === 'template_batch' ? ' on' : '')}
                            onClick={() => setReplyMode('template_batch')}
                          >
                            <span className="growth-mode-card-title">{t('leadG.s4.simpleTplTitle')}</span>
                            <span className="growth-mode-card-desc">{t('leadG.s4.simpleTplDesc')}</span>
                          </button>
                        </div>

                        {replyMode === 'template_batch' && (
                          <div className="growth-script-box">
                            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                              <span className="field-lb" style={{ margin: 0 }}>
                                {t('leadG.s4.simpleTplLb', { n: scriptTemplatesList.length })}
                              </span>
                              <Button size="sm" kind="ghost" onClick={fillSampleTopicScripts}>
                                {t('leadG.s4.loadSampleSimpleBtn')}
                              </Button>
                            </div>
                            <Textarea
                              rows={3}
                              value={scriptTemplatesText}
                              onChange={setScriptTemplatesText}
                              placeholder={t('leadG.s4.simpleTplPh')}
                            />
                          </div>
                        )}

                        <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' }}>
                          <Button
                            onClick={() => runDraftSafely(batchTargetLeads.map((x) => x.id), false)}
                            busy={draftAction.busy}
                            disabled={!batchTargetLeads.length}
                          >
                            {t('leadG.s4.genRepliesSimpleBtn', { n: batchTargetLeads.length })}
                          </Button>
                          <Button
                            kind="primary"
                            onClick={() => void publishAction.run(batchTargetLeads)}
                            busy={publishAction.busy}
                            disabled={!batchTargetLeads.length}
                          >
                            {isTestMode
                              ? t('leadG.s4.previewSendSimpleBtn', { n: batchTargetLeads.length })
                              : t('leadG.s4.confirmPublishSimpleBtn', { n: batchTargetLeads.length })}
                          </Button>
                        </div>
                      </Stack>
                    </Card>
                  </>
                )}

                {/* 最近一次批量给视频发主题评论的执行报告 */}
                {batchSendReport && (
                  <div className={'growth-risk-box ' + ((batchSendReport.failed ?? 0) > 0 ? 'warn' : 'ok')}>
                    <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                      <span className="growth-risk-title">
                        {t('leadG.s4.recentBatchReport', {
                          sent: batchSendReport.sent ?? batchSendReport.published ?? 0,
                          skipped: batchSendReport.skipped ?? 0,
                          failed: batchSendReport.failed ?? 0,
                        })}
                      </span>
                      <div className="hstack" style={{ gap: 6 }}>
                        {batchCommentVideos.length > 0 && (
                          <Button size="sm" onClick={() => setBatchCommentOpen(true)}>
                            {t('leadG.s4.viewFullReport')}
                          </Button>
                        )}
                        <Button size="sm" kind="ghost" onClick={() => setBatchSendReport(null)}>
                          {t('leadG.common.collapse')}
                        </Button>
                      </div>
                    </div>
                  </div>
                )}

                {/* 线索 AI 拟稿、演练校验与安全发布主控卡 */}
                <Card
                  title={
                    showDetails ? (
                      t('leadG.s4.workbenchTitlePro', { n: filteredItems.length })
                    ) : (
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <span>{t('leadG.s4.workbenchTitleSimple', { n: filteredItems.length })}</span>
                        <Badge tone="info">{t('leadG.s4.dailyRemainBadge', { n: dailyRemaining })}</Badge>
                      </div>
                    )
                  }
                  subtitle={showDetails ? t('leadG.s4.workbenchSubPro') : undefined}
                  actions={
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      {showDetails && selectedVideoCount > 0 && (
                        <Button size="sm" onClick={() => openBatchCommentModal(selectedVideosList)}>
                          {t('leadG.s4.batchSelectedVidPro', { n: selectedVideoCount })}
                        </Button>
                      )}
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
                    {/* 闸门透明状态条（仅管理员专业视图显示；普通用户已用上方「今日还可发 N 条」小徽章替代） */}
                    {showDetails && (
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
                        <span>
                          {t('leadG.s4.curGatePrefix')}
                          <strong>
                            {riskConfig.dry_run
                              ? t('leadG.s4.gateStateDry')
                              : isGlobalCommentReady
                                ? t('leadG.s4.gateStateReady')
                                : !gates.allow_write
                                  ? t('leadG.s4.gateStateWriteLock')
                                  : t('leadG.s4.gateStateCommentLock')}
                          </strong>
                        </span>
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={openAntiBanPanel}
                        >
                          {t('leadG.s4.tuneAntiBanBtn')}
                        </button>
                      </div>
                    )}

                    {/* 筛选 + 批量拟稿/演练/发布控制条 */}
                    <div className="growth-filter-bar">
                      <div className="hstack" style={{ gap: 6, flex: '1 1 320px', flexWrap: 'wrap' }}>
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
                        <div style={{ minWidth: 160, flex: '1 1 180px', maxWidth: 230 }}>
                          <Input
                            value={searchQuery}
                            onChange={setSearchQuery}
                            placeholder={showDetails ? t('leadG.s4.searchPhPro') : t('leadG.s4.searchPhSimple')}
                          />
                        </div>
                        {showDetails && (
                          <>
                            <Button
                              size="sm"
                              onClick={() => runDraftSafely(batchTargetLeads.map((x) => x.id), false)}
                              busy={draftAction.busy}
                              disabled={!batchTargetLeads.length}
                            >
                              {replyMode === 'template_batch'
                                ? t('leadG.s4.fillByTplBtn', { n: batchTargetLeads.length })
                                : t('leadG.s4.aiBatchGenBtn', { n: batchTargetLeads.length })}
                            </Button>
                            <Button
                              size="sm"
                              onClick={() => void publishAction.run(batchTargetLeads, true)}
                              busy={publishAction.busy}
                              disabled={!batchTargetLeads.length}
                            >
                              {t('leadG.s4.dryRunBatchBtn', { n: batchTargetLeads.length })}
                            </Button>
                            <Button
                              size="sm"
                              kind="primary"
                              onClick={() => void publishAction.run(batchTargetLeads)}
                              busy={publishAction.busy}
                              disabled={!batchTargetLeads.length}
                            >
                              {riskConfig.dry_run
                                ? t('leadG.s4.dryPublishBatchBtn', { n: batchTargetLeads.length })
                                : t('leadG.s4.livePublishBatchBtn', { n: batchTargetLeads.length })}
                            </Button>
                          </>
                        )}
                      </div>
                    </div>

                    <LeadQueueList mode="reply" ctx={ctx} />
                  </Stack>
                </Card>

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={
                    showDetails
                      ? t('leadG.s4.footerPendingPro')
                      : t('leadG.s4.footerPendingSimple')
                  }
                  readyHint={
                    showDetails
                      ? t('leadG.s4.footerReadyPro')
                      : t('leadG.s4.footerReadySimple')
                  }
                />
              </>
  )
}
