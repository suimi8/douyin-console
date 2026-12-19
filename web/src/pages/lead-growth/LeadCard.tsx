import { Badge, Button, Textarea, ago, fmtNum } from '../../components/ui'
import { t, useLang } from '../../i18n'
import { safeExternalUrl } from '../../lib/safeUrl'
import { getStatusMeta } from './constants'
import { getRecommendedActionMeta, scoreTier, sourceLabel } from './helpers'
import type { LeadItem } from './types'
import type { LeadGrowthController } from './useLeadGrowthController'

export interface LeadCardProps {
  item: LeadItem
  inGroup?: boolean
  mode?: 'inspect' | 'reply'
  ctx: LeadGrowthController
}

export function LeadCard({ item, inGroup: inGroupProp = false, mode: modeProp = 'reply', ctx }: LeadCardProps) {
  useLang()
  const opts = { inGroup: inGroupProp, mode: modeProp }
  const {
    draftAction, draftEdits, handleCopyDmOpener, handleOpenSimpleDm, handleStepChange,
    hookImWelcome, isTestMode, navigate, publishAction, replyMode,
    runDraftSafely, selectedLeadIds, setDraftEdits, setIntentTagFilter, setSelectedLeadIds,
    showDetails, statusAction, toggleLeadSelection,
  } = ctx
    const mode = opts?.mode ?? 'reply'
    const inGroup = Boolean(opts?.inGroup)
    const src = sourceLabel(item)
    const stMeta = getStatusMeta(item.status)
    const simpleStatusLabel =
      item.status === 'drafted'
        ? t('leadG.status.simplePending')
        : item.status === 'replied'
          ? t('leadG.status.simpleReplied')
          : item.status === 'converted'
            ? t('leadG.status.simpleConverted')
            : item.status === 'dm_inbound'
              ? t('leadG.status.simpleDm')
              : item.status === 'skipped'
                ? t('leadG.status.skipped')
                : t('leadG.status.new')
    const score = item.intent_score ?? 60
    const draftVal = draftEdits[item.id] ?? item.draft_reply ?? item.reply_text ?? ''
    const checked = !!selectedLeadIds[item.id]
    const displayName = item.author_name || item.nickname || item.author_uid || t('leadG.common.douyinUser')
    const videoTitle = item.aweme_desc || item.video_title || item.room_title || item.aweme_id || t('leadG.common.publicContentLead')
    const commentTime = item.comment_create_time || item.created_at || item.updated_at
    const actionMeta = getRecommendedActionMeta(item.recommended_action)
    const dmOpenerText = (item.dm_opener || hookImWelcome || '').trim()

    if (!showDetails) {
      return (
        <div key={item.id} className="simple-lead-card">
          <div className="simple-lead-head">
            <div className="simple-lead-author">
              <input
                type="checkbox"
                checked={checked}
                onChange={() => toggleLeadSelection(item.id)}
                aria-label={t('leadG.card.selectCustomerAria', { name: displayName })}
              />
              {safeExternalUrl(item.peer_url) ? (
                <a
                  href={safeExternalUrl(item.peer_url)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="growth-peer-link"
                  title={t('leadG.card.viewProfileTitle')}
                >
                  <span>{displayName}</span>
                  <span aria-hidden="true" style={{ fontSize: 11, opacity: 0.72 }}>
                    ↗
                  </span>
                </a>
              ) : (
                <span>{displayName}</span>
              )}
              {item.peer_ip_label && <span className="growth-ip-pill">📍 {item.peer_ip_label}</span>}
              {mode === 'inspect' ? (
                <span className={`growth-score-pill ${scoreTier(score)}`}>
                  {score >= 75
                    ? t('leadG.card.highIntentScore', { score })
                    : score >= 60
                      ? t('leadG.card.midIntent')
                      : t('leadG.card.lowIntent')}
                </span>
              ) : (
                <Badge tone={stMeta.tone}>{simpleStatusLabel}</Badge>
              )}
            </div>
            <span className="hint">{ago(commentTime)}</span>
          </div>

          {/* 仅在列表平铺视图下显示精简来源视频链接，按视频分组时绝不重复 */}
          {!inGroup && safeExternalUrl(item.video_url) && (
            <div style={{ fontSize: 12, color: 'var(--fg2)' }}>
              {t('leadG.card.fromVideo')}
              <a
                href={safeExternalUrl(item.video_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-author-link"
                title={videoTitle}
              >
                {videoTitle.length > 42 ? `${videoTitle.slice(0, 42)}…` : videoTitle} ↗
              </a>
            </div>
          )}

          <div className="simple-lead-comment">{item.content || item.comment_text || '—'}</div>

          {mode === 'reply' ? (
            <div className="growth-lead-draft">
              <span className="field-lb">{t('leadG.card.replyContentLb')}</span>
              <Textarea
                rows={2}
                value={draftVal}
                onChange={(val) => setDraftEdits((prev) => ({ ...prev, [item.id]: val }))}
                placeholder={t('leadG.card.replyContentPhSimple')}
              />
            </div>
          ) : (
            draftVal.trim() && (
              <div className="hint" style={{ color: 'var(--fg2)' }}>
                {t('leadG.card.hasDraftSimple', { text: draftVal.trim() })}
              </div>
            )
          )}

          {item.published_reply && (
            <div className="hint" style={{ color: 'var(--ok)' }}>
              {t('leadG.card.sentSimple', { text: item.published_reply })}
            </div>
          )}
          {item.error && (
            <div className="hint" style={{ color: 'var(--bad)' }}>
              {t('leadG.card.sendFailSimple', { err: item.error })}
            </div>
          )}

          <div className="simple-lead-actions">
            {mode === 'reply' ? (
              <>
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => void publishAction.run([item])}
                    busy={publishAction.busy}
                    disabled={!draftVal.trim()}
                  >
                    {isTestMode ? t('leadG.card.previewOne') : t('leadG.card.sendOne')}
                  </Button>
                  <Button size="sm" onClick={() => runDraftSafely([item.id], true)} busy={draftAction.busy}>
                    {t('leadG.card.regen')}
                  </Button>
                </div>
                {item.status !== 'skipped' && (
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => void statusAction.run(item.id, 'skipped')}
                    busy={statusAction.busy}
                  >
                    {t('leadG.common.delete')}
                  </Button>
                )}
              </>
            ) : (
              <>
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => {
                      setSelectedLeadIds((prev) => ({ ...prev, [item.id]: true }))
                      handleStepChange('reply')
                    }}
                  >
                    {t('leadG.card.goReplySimple')}
                  </Button>
                  <Button
                    size="sm"
                    title={dmOpenerText ? t('leadG.card.dmTitleWithOpener') : t('leadG.card.dmTitleNoOpener')}
                    onClick={() => handleOpenSimpleDm(item, dmOpenerText)}
                  >
                    {t('leadG.common.goImSimple')}
                  </Button>
                </div>
                <div className="hstack" style={{ gap: 4, flexWrap: 'wrap' }}>
                  {item.status !== 'converted' && (
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => void statusAction.run(item.id, 'converted')}
                      busy={statusAction.busy}
                    >
                      {t('leadG.common.markConverted')}
                    </Button>
                  )}
                  {item.status !== 'skipped' && (
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => void statusAction.run(item.id, 'skipped')}
                      busy={statusAction.busy}
                    >
                      {t('leadG.common.skip')}
                    </Button>
                  )}
                </div>
              </>
            )}
          </div>
        </div>
      )
    }

    return (
      <div key={item.id} className="growth-lead-card">
        <div className="growth-lead-hd">
          <div className="growth-lead-meta">
            <input
              type="checkbox"
              checked={checked}
              onChange={() => toggleLeadSelection(item.id)}
              aria-label={t('leadG.card.selectLeadAria', { name: displayName })}
            />
            {safeExternalUrl(item.peer_url) ? (
              <a
                href={safeExternalUrl(item.peer_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-peer-link"
                title={t('leadG.card.viewCommenterTitle')}
              >
                <span>{displayName}</span>
                <span aria-hidden="true" style={{ fontSize: 11, opacity: 0.78 }}>
                  ↗
                </span>
              </a>
            ) : (
              <strong style={{ fontSize: 14, color: 'var(--fg)' }}>{displayName}</strong>
            )}
            {item.peer_ip_label && (
              <span className="growth-ip-pill" title={t('leadG.card.ipTitle', { ip: item.peer_ip_label })}>
                📍 {item.peer_ip_label}
              </span>
            )}
            <Badge tone={src.tone}>{src.label}</Badge>
            <Badge tone={stMeta.tone}>{stMeta.label}</Badge>
            <span className={`growth-score-pill ${scoreTier(score)}`}>{t('leadG.card.intentScorePill', { score })}</span>
            {actionMeta && <span className={`growth-action-pill ${actionMeta.cls}`}>{actionMeta.label}</span>}
            {item.comment_digg_count !== undefined && item.comment_digg_count > 0 && (
              <span className="growth-metric-chip" title={t('leadG.card.commentLikesTitle')}>
                👍 {fmtNum(item.comment_digg_count)}
              </span>
            )}
          </div>
          <span className="hint" title={t('leadG.card.commentTimeTitle')}>
            {ago(commentTime)}
          </span>
        </div>

        {/* 仅在列表平铺视图下渲染视频来源溯源条；按视频分组时组头已展示，不再每条重复 */}
        {!inGroup && (
          <div className="growth-source-bar">
            <div className="growth-source-main">
              <span aria-hidden="true">{item.room_id && !item.aweme_id ? '📺' : '🎬'}</span>
              {safeExternalUrl(item.video_url) ? (
                <a
                  href={safeExternalUrl(item.video_url)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="growth-source-link"
                  title={videoTitle}
                >
                  {videoTitle}
                </a>
              ) : (
                <span style={{ color: 'var(--fg)', fontWeight: 500 }}>{videoTitle}</span>
              )}
              {item.aweme_author &&
                (safeExternalUrl(item.author_url) ? (
                  <a
                    href={safeExternalUrl(item.author_url)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="growth-author-link"
                    title={t('leadG.card.viewAuthorTitle')}
                  >
                    @{item.aweme_author} ↗
                  </a>
                ) : (
                  <span className="growth-author-link">@{item.aweme_author}</span>
                ))}
              {item.video_relevance_score !== undefined && (
                <span className="growth-metric-chip" title={t('leadG.card.videoRelTitle')}>
                  {t('leadG.card.videoRelChip', { score: Math.round(item.video_relevance_score) })}
                </span>
              )}
              {(item.aweme_comment_count !== undefined || item.aweme_digg_count !== undefined) && (
                <span className="hint" style={{ fontVariantNumeric: 'tabular-nums' }}>
                  {item.aweme_comment_count !== undefined ? `💬 ${fmtNum(item.aweme_comment_count)}` : ''}
                  {item.aweme_comment_count !== undefined && item.aweme_digg_count !== undefined ? ' · ' : ''}
                  {item.aweme_digg_count !== undefined ? `❤️ ${fmtNum(item.aweme_digg_count)}` : ''}
                </span>
              )}
            </div>
            {safeExternalUrl(item.video_url) && (
              <a
                href={safeExternalUrl(item.video_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-source-pill"
                title={t('leadG.card.openOrigVideoTitle')}
              >
                {t('leadG.card.openOrigVideo')}
              </a>
            )}
          </div>
        )}

        {((item.intent_tags && item.intent_tags.length > 0) ||
          (item.matched_keywords && item.matched_keywords.length > 0) ||
          item.intent_reason) && (
          <div className="growth-kw-chips">
            {item.intent_tags?.map((tag) => (
              <button
                key={tag}
                type="button"
                className="growth-intent-tag"
                title={t('leadG.card.filterByTagTitle', { tag })}
                onClick={() => setIntentTagFilter((cur) => (cur === tag ? 'all' : tag))}
              >
                🏷️ {tag}
              </button>
            ))}
            {item.matched_keywords?.map((kw) => (
              <span key={kw} className="growth-kw-chip">
                {t('leadG.card.matchedKw', { kw })}
              </span>
            ))}
            {item.intent_reason && (
              <span className="growth-intent-reason" title={t('leadG.card.intentReasonTitle')}>
                💡 {item.intent_reason}
              </span>
            )}
          </div>
        )}

        <blockquote className="growth-lead-quote">「{item.content || item.comment_text || '—'}」</blockquote>

        {mode === 'reply' ? (
          <div className="growth-lead-draft">
            <span className="field-lb">{t('leadG.card.aiDraftLb')}</span>
            <Textarea
              rows={2}
              value={draftVal}
              onChange={(val) => setDraftEdits((prev) => ({ ...prev, [item.id]: val }))}
              placeholder={t('leadG.card.aiDraftPh')}
            />
          </div>
        ) : (
          draftVal.trim() && (
            <div className="hint" style={{ color: 'var(--fg2)' }}>
              {t('leadG.card.hasDraftPro', { text: draftVal.trim() })}
            </div>
          )
        )}

        {item.dm_opener && (
          <div className="growth-dm-opener">
            <span style={{ flex: '1 1 260px', minWidth: 0 }}>
              <strong>{t('leadG.card.dmOpenerLb')}</strong>
              {item.dm_opener}
            </span>
            <Button size="sm" kind="ghost" onClick={() => handleCopyDmOpener(item.dm_opener!)}>
              {t('leadG.card.copyBtn')}
            </Button>
          </div>
        )}

        {item.published_reply && (
          <div className="hint" style={{ color: 'var(--ok)' }}>
            {t('leadG.card.sentPro', { text: item.published_reply })}
          </div>
        )}
        {item.error && (
          <div className="hint" style={{ color: 'var(--bad)' }}>
            {t('leadG.card.errPro', { err: item.error })}
          </div>
        )}

        <div className="growth-lead-ft">
          {mode === 'reply' ? (
            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <Button size="sm" onClick={() => runDraftSafely([item.id], true)} busy={draftAction.busy}>
                {replyMode === 'template_batch' ? t('leadG.card.fillTplBtn') : t('leadG.card.aiRewriteBtn')}
              </Button>
              <Button
                size="sm"
                onClick={() => void publishAction.run([item], true)}
                busy={publishAction.busy}
                disabled={!draftVal.trim()}
              >
                {t('leadG.card.dryRunBtn')}
              </Button>
              <Button
                size="sm"
                kind="primary"
                onClick={() => void publishAction.run([item], false)}
                busy={publishAction.busy}
                disabled={!draftVal.trim()}
              >
                {t('leadG.card.publishBtn')}
              </Button>
            </div>
          ) : (
            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <Button
                size="sm"
                kind="primary"
                onClick={() => {
                  setSelectedLeadIds((prev) => ({ ...prev, [item.id]: true }))
                  handleStepChange('reply')
                }}
              >
                {t('leadG.card.goStep4Btn')}
              </Button>
              {item.status !== 'converted' && (
                <Button
                  size="sm"
                  onClick={() => void statusAction.run(item.id, 'converted')}
                  busy={statusAction.busy}
                >
                  {t('leadG.common.markConverted')}
                </Button>
              )}
              {item.status !== 'skipped' && (
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={() => void statusAction.run(item.id, 'skipped')}
                  busy={statusAction.busy}
                >
                  {t('leadG.common.skip')}
                </Button>
              )}
            </div>
          )}

          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
            {mode === 'reply' && item.status !== 'converted' && (
              <Button
                size="sm"
                onClick={() => void statusAction.run(item.id, 'converted')}
                busy={statusAction.busy}
              >
                {t('leadG.common.markConverted')}
              </Button>
            )}
            {mode === 'reply' && item.status !== 'skipped' && (
              <Button
                size="sm"
                kind="ghost"
                onClick={() => void statusAction.run(item.id, 'skipped')}
                busy={statusAction.busy}
              >
                {t('leadG.common.skip')}
              </Button>
            )}
            {!item.dm_opener && dmOpenerText && (
              <Button
                size="sm"
                title={t('leadG.card.copyDmTitle', { text: dmOpenerText })}
                onClick={() => handleCopyDmOpener(dmOpenerText)}
              >
                {t('leadG.card.copyDmBtn')}
              </Button>
            )}
            <Button
              size="sm"
              onClick={() =>
                navigate(`/interaction?tab=im${item.author_uid ? `&peer=${encodeURIComponent(item.author_uid)}` : ''}`)
              }
            >
              {t('leadG.common.goIm')}
            </Button>
          </div>
        </div>
      </div>
    )
}
