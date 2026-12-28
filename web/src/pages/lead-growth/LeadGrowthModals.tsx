import { Badge, Button, ErrorBox, Input, Modal, Stack, Textarea, fmtNum } from '../../components/ui'
import { t, useLang } from '../../i18n'
import { getTopicTemplateVars, getTopicTokens } from './constants'
import type { LeadGrowthController } from './useLeadGrowthController'

export function LeadGrowthModals({ ctx }: { ctx: LeadGrowthController }) {
  const [lang] = useLang()
  const topicTemplateVars = getTopicTemplateVars(lang)
  const topicTok = getTopicTokens(lang)
  const {
    batchCommentOpen, batchCommentPreviewAction, batchCommentSendAction, batchCommentVideos, batchCustomEdits,
    batchFormWarn, batchPreviewItems, batchSendReport, batchTopicInputRef, commentTopic,
    dailyRemaining, fillSampleTopicScripts, gates, insertTemplatePlaceholder, isGlobalCommentReady,
    keywordsList, newModalName, newModalOpen, previewModal, quota,
    replyMode, saveCampaignAction, scriptTemplatesList, scriptTemplatesText, setBatchCommentOpen,
    setBatchCustomEdits, setBatchFormWarn, setCommentTopic, setNewModalName, setNewModalOpen,
    setPreviewModal, setReplyMode, setScriptTemplatesText, showDetails, validateBatchCommentBeforeRun,
  } = ctx
  return (
    <>
      {/* 新建任务弹窗 */}
      <Modal
        open={newModalOpen}
        title={t('leadG.modal.newTitle')}
        onClose={() => setNewModalOpen(false)}
        width={460}
        footer={
          <>
            <Button onClick={() => setNewModalOpen(false)}>{t('leadG.common.cancel')}</Button>
            <Button
              kind="primary"
              busy={saveCampaignAction.busy}
              onClick={async () => {
                const res = await saveCampaignAction.run({
                  nameOverride: newModalName || t('leadG.preset.defaultNewTask'),
                  createNew: true,
                })
                if (res) setNewModalOpen(false)
              }}
            >
              {t('leadG.modal.createSave')}
            </Button>
          </>
        }
      >
        <Stack gap={10}>
          <div className="field">
            <span className="field-lb">{t('leadG.modal.taskNameLb')}</span>
            <Input
              value={newModalName}
              onChange={setNewModalName}
              placeholder={t('leadG.modal.taskNamePh')}
              autoFocus
            />
          </div>
          <p className="hint" style={{ margin: 0 }}>
            {showDetails
              ? t('leadG.modal.newHintPro', { n: keywordsList.length })
              : t('leadG.modal.newHintSimple', { n: keywordsList.length })}
          </p>
        </Stack>
      </Modal>

      {/* 批量给选中他人视频发主题评论弹窗 */}
      <Modal
        open={batchCommentOpen}
        title={t('leadG.modal.batchTitle', { n: batchCommentVideos.length })}
        onClose={() => {
          if (!batchCommentSendAction.busy) {
            setBatchFormWarn('')
            setBatchCommentOpen(false)
          }
        }}
        width={760}
        footer={
          <div className="hstack" style={{ justifyContent: 'space-between', width: '100%', flexWrap: 'wrap', gap: 8 }}>
            <Button
              kind="ghost"
              disabled={batchCommentSendAction.busy}
              onClick={() => {
                setBatchFormWarn('')
                setBatchCommentOpen(false)
              }}
            >
              {t('leadG.common.close')}
            </Button>
            <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
              <Button
                busy={batchCommentPreviewAction.busy}
                disabled={batchCommentSendAction.busy || batchCommentVideos.length === 0}
                onClick={() => {
                  if (!validateBatchCommentBeforeRun(false)) return
                  void batchCommentPreviewAction.run(batchCommentVideos)
                }}
              >
                {batchCommentPreviewAction.busy ? t('leadG.modal.previewBusy') : t('leadG.modal.previewBtn')}
              </Button>
              <Button
                kind="primary"
                busy={batchCommentSendAction.busy}
                disabled={batchCommentPreviewAction.busy || batchCommentVideos.length === 0}
                onClick={() => {
                  if (!validateBatchCommentBeforeRun(true)) return
                  void batchCommentSendAction.run(batchCommentVideos)
                }}
              >
                {batchCommentSendAction.busy
                  ? t('leadG.modal.sendBusy')
                  : t('leadG.modal.sendBtn', { n: batchCommentVideos.length })}
              </Button>
            </div>
          </div>
        }
      >
        <Stack gap={12}>
          {/* 安全闸门状态条 */}
          <div className={'growth-risk-box' + (isGlobalCommentReady ? ' ok' : ' warn')}>
            {showDetails ? (
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <span className="growth-risk-title">
                  {isGlobalCommentReady ? t('leadG.modal.gateOnPro') : t('leadG.modal.gateOffPro')}
                </span>
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Badge tone={gates.allow_write ? 'ok' : 'neutral'}>
                    {t('growthUi.gate.writeState', { state: gates.allow_write ? t('growthUi.common.enabled') : t('growthUi.common.disabled') })}
                  </Badge>
                  <Badge tone={!gates.comment_ai_dry_run ? 'ok' : 'warn'}>
                    {!gates.comment_ai_dry_run ? t('leadG.modal.commentLiveOn') : t('leadG.modal.commentLiveLock')}
                  </Badge>
                  <Badge tone="info">
                    {t('leadG.modal.dailyQuota', { rem: dailyRemaining, limit: quota.daily_limit })}
                  </Badge>
                </div>
              </div>
            ) : (
              <span className="growth-risk-title">
                {isGlobalCommentReady
                  ? t('leadG.modal.gateOnSimple', { rem: dailyRemaining, limit: quota.daily_limit })
                  : t('leadG.modal.gateOffSimple')}
              </span>
            )}
          </div>

          {batchFormWarn && (
            <div className="growth-risk-box warn" role="status">
              <div className="hstack" style={{ justifyContent: 'space-between', gap: 8 }}>
                <span className="growth-risk-title">⚠️ {batchFormWarn}</span>
                <Button size="sm" kind="ghost" onClick={() => setBatchFormWarn('')}>
                  {t('leadG.common.gotIt')}
                </Button>
              </div>
            </div>
          )}

          <ErrorBox
            error={batchCommentPreviewAction.error || batchCommentSendAction.error}
            onClose={() => {
              batchCommentPreviewAction.clear()
              batchCommentSendAction.clear()
            }}
          />

          {/* 主题与模式配置（与主工作台双向同步） */}
          <div className="field">
            <span className="field-lb">{t('leadG.modal.topicLb')}</span>
            <input
              ref={batchTopicInputRef}
              className="input"
              type="text"
              value={commentTopic}
              onChange={(e) => {
                setCommentTopic(e.target.value)
                if (batchFormWarn) setBatchFormWarn('')
                if (batchCommentPreviewAction.error) batchCommentPreviewAction.clear()
                if (batchCommentSendAction.error) batchCommentSendAction.clear()
              }}
              placeholder={t('leadG.modal.topicPh')}
              style={
                batchFormWarn
                  ? {
                      borderColor: 'var(--warn)',
                      boxShadow: '0 0 0 2px color-mix(in srgb, var(--warn) 25%, transparent)',
                    }
                  : undefined
              }
            />
          </div>

          <div className="growth-mode-switch" role="radiogroup" aria-label={t('leadG.modal.batchModeAria')}>
            <button
              type="button"
              role="radio"
              aria-checked={replyMode === 'ai_topic'}
              className={'growth-mode-card' + (replyMode === 'ai_topic' ? ' on' : '')}
              onClick={() => {
                setReplyMode('ai_topic')
                setBatchFormWarn('')
                batchCommentPreviewAction.clear()
                batchCommentSendAction.clear()
              }}
            >
              <span className="growth-mode-card-title">{t('leadG.modal.aiModeTitle')}</span>
              <span className="growth-mode-card-desc">{t('leadG.modal.aiModeDesc')}</span>
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={replyMode === 'template_batch'}
              className={'growth-mode-card' + (replyMode === 'template_batch' ? ' on' : '')}
              onClick={() => {
                setReplyMode('template_batch')
                setBatchFormWarn('')
                batchCommentPreviewAction.clear()
                batchCommentSendAction.clear()
              }}
            >
              <span className="growth-mode-card-title">{t('leadG.modal.tplModeTitle', { n: scriptTemplatesList.length })}</span>
              <span className="growth-mode-card-desc">{t('leadG.modal.tplModeDesc')}</span>
            </button>
          </div>

          {replyMode === 'template_batch' && (
            <div className="growth-script-box">
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                <span className="field-lb" style={{ margin: 0 }}>
                  {t('leadG.modal.tplBoxLb', { n: scriptTemplatesList.length })}
                </span>
                <Button size="sm" kind="ghost" onClick={fillSampleTopicScripts}>
                  {t('leadG.modal.fillSamples')}
                </Button>
              </div>
              {showDetails && (
                <div className="growth-var-chips">
                  {topicTemplateVars.map((v) => (
                    <button
                      key={v.token}
                      type="button"
                      className="growth-var-chip"
                      onClick={() => insertTemplatePlaceholder(v.token)}
                    >
                      + {v.token}
                    </button>
                  ))}
                </div>
              )}
              <Textarea
                rows={3}
                value={scriptTemplatesText}
                onChange={(val) => {
                  setScriptTemplatesText(val)
                  if (batchFormWarn) setBatchFormWarn('')
                  if (batchCommentPreviewAction.error) batchCommentPreviewAction.clear()
                  if (batchCommentSendAction.error) batchCommentSendAction.clear()
                }}
                placeholder={
                  showDetails
                    ? t('leadG.modal.tplPhPro', topicTok)
                    : t('leadG.modal.tplPhSimple')
                }
              />
            </div>
          )}

          {/* 演练预览可编辑卡片区 */}
          {batchPreviewItems.length > 0 && !batchSendReport && (
            <div className="growth-batch-list">
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                <strong style={{ fontSize: 13 }}>
                  {t('leadG.modal.previewListTitle', { n: batchPreviewItems.length })}
                </strong>
                <span className="hint">{t('leadG.modal.previewListHint')}</span>
              </div>
              {batchPreviewItems.map((it, idx) => {
                const textVal = batchCustomEdits[it.aweme_id] ?? it.comment_text ?? ''
                const modeLabel =
                  it.mode === 'template_batch'
                    ? t('leadG.modal.modeTplBadge')
                    : it.mode === 'custom'
                      ? t('leadG.modal.modeCustomBadge')
                      : t('leadG.modal.modeAiBadge')
                return (
                  <div key={it.aweme_id || idx} className="growth-batch-card">
                    <div className="hstack" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <div className="hstack" style={{ gap: 6, minWidth: 0, flex: '1 1 260px' }}>
                        <strong style={{ fontSize: 12.5 }} className="clamp-1" title={it.title}>
                          {idx + 1}. {it.title || t('leadG.common.douyinVideo', { id: it.aweme_id })}
                        </strong>
                        {it.author_name && <span className="hint">@{it.author_name}</span>}
                      </div>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Badge tone="info">{modeLabel}</Badge>
                        <Badge tone={it.ok === false ? 'bad' : 'warn'}>
                          {it.ok === false ? t('leadG.modal.needsFix') : t('leadG.modal.dryRunPass')}
                        </Badge>
                      </div>
                    </div>
                    <Textarea
                      rows={2}
                      value={textVal}
                      onChange={(val) =>
                        setBatchCustomEdits((prev) => ({ ...prev, [it.aweme_id]: val }))
                      }
                      placeholder={t('leadG.modal.editCommentPh')}
                    />
                    <div
                      className="hstack"
                      style={{ justifyContent: showDetails ? 'space-between' : 'flex-end', fontSize: 11.5 }}
                    >
                      {showDetails && <span className="hint">aweme_id: {it.aweme_id}</span>}
                      <span className="hint" style={{ color: textVal.length > 120 ? 'var(--bad)' : undefined }}>
                        {t('leadG.common.charsLimit', { n: textVal.length, max: 120 })}
                      </span>
                    </div>
                    {it.error && (
                      <div className="hint" style={{ color: 'var(--bad)' }}>
                        ❌ {it.error}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}

          {/* 真实发送执行结果报告 */}
          {batchSendReport && (
            <div className="growth-batch-list">
              <div
                className={
                  'growth-risk-box ' + ((batchSendReport.failed ?? 0) > 0 ? 'warn' : 'ok')
                }
              >
                <span className="growth-risk-title">
                  {t('leadG.modal.batchReportSummary', {
                    sent: batchSendReport.sent ?? batchSendReport.published ?? 0,
                    skipped: batchSendReport.skipped ?? 0,
                    failed: batchSendReport.failed ?? 0,
                  })}
                </span>
              </div>
              {(batchSendReport.items ?? batchSendReport.results ?? []).map((it, idx) => {
                const isSent = it.ok === true && it.status === 'sent'
                const isSkipped = it.status === 'skipped'
                const detail = it.error || it.reason
                return (
                  <div key={it.aweme_id || idx} className="growth-batch-card">
                    <div className="hstack" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: 12.5 }}>
                        {idx + 1}. {it.title || t('leadG.common.douyinVideo', { id: it.aweme_id })}
                      </strong>
                      <Badge tone={isSent ? 'ok' : isSkipped ? 'neutral' : 'bad'}>
                        {isSent ? t('leadG.modal.sentOk') : isSkipped ? t('leadG.status.skipped') : t('leadG.modal.sentFail')}
                      </Badge>
                    </div>
                    {it.comment_text && <div style={{ fontSize: 12.5 }}>{it.comment_text}</div>}
                    {showDetails && it.reply_cid && (
                      <div className="hint" style={{ color: 'var(--ok)' }}>
                        {t('leadG.modal.replyCid', { cid: it.reply_cid })}
                      </div>
                    )}
                    {detail && (
                      <div className="hint" style={{ color: 'var(--warn)' }}>
                        {t('leadG.modal.detailNote', { detail })}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}

          {/* 未生成预览前展示目标视频清单 */}
          {batchPreviewItems.length === 0 && !batchSendReport && (
            <div className="growth-batch-list">
              <span className="field-lb">{t('leadG.modal.targetVideosLb', { n: batchCommentVideos.length })}</span>
              {batchCommentVideos.slice(0, 12).map((v, idx) => (
                <div key={v.aweme_id} className="growth-batch-target-row">
                  <span style={{ fontWeight: 600, minWidth: 0, flex: 1 }} className="clamp-1" title={v.desc}>
                    {idx + 1}. {v.desc}
                  </span>
                  {v.author_name && <span className="hint">@{v.author_name}</span>}
                  <span className="hint">💬 {fmtNum(v.comment_count)}</span>
                </div>
              ))}
              {batchCommentVideos.length > 12 && (
                <span className="hint">{t('leadG.modal.moreTargetVideos', { n: batchCommentVideos.length - 12 })}</span>
              )}
            </div>
          )}
        </Stack>
      </Modal>

      {/* 演练预览 / 发布报告弹窗 */}
      <Modal
        open={previewModal.open}
        title={previewModal.title}
        onClose={() => setPreviewModal((prev) => ({ ...prev, open: false }))}
        width={620}
        footer={
          <Button kind="primary" onClick={() => setPreviewModal((prev) => ({ ...prev, open: false }))}>
            {t('leadG.common.gotIt')}
          </Button>
        }
      >
        <Stack gap={10}>
          <div style={{ fontSize: 13, fontWeight: 600 }}>{previewModal.summary}</div>
          {(previewModal.items ?? []).map((res, idx) => {
            const rid = res.lead_id ?? res.id
            const replyText = res.draft ?? res.reply_text
            const detailText = res.detail ?? res.error ?? res.reason
            const failed = res.ok === false || res.status === 'failed'
            const isDry = Boolean(res.dry_run || res.status === 'dry_run')
            return (
              <div
                key={String(rid ?? idx)}
                className="card"
                style={{ padding: '10px 12px', background: 'var(--bg3)' }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4 }}>
                  <span className="hint">
                    {showDetails
                      ? t('leadG.modal.leadIndexPro', { id: rid ?? idx + 1 })
                      : t('leadG.modal.leadIndexSimple', { n: idx + 1 })}
                  </span>
                  <Badge tone={failed ? 'bad' : isDry ? 'warn' : res.status === 'skipped' ? 'neutral' : 'ok'}>
                    {failed
                      ? t('leadG.modal.resBlockedFail')
                      : isDry
                        ? t('leadG.modal.dryRunPass')
                        : res.status === 'skipped'
                          ? t('leadG.status.skipped')
                          : t('leadG.modal.resPublished')}
                  </Badge>
                </div>
                {replyText && <div style={{ fontSize: 13 }}>{replyText}</div>}
                {detailText && (
                  <div className="hint" style={{ color: 'var(--warn)', marginTop: 4 }}>
                    {detailText}
                  </div>
                )}
              </div>
            )
          })}
        </Stack>
      </Modal>
    </>
  )
}
