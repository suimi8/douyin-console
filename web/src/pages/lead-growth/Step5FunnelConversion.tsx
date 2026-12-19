import type { TableColumn } from '../../components/ui'
import { Badge, Button, Card, Empty, Stack, Table, ago, fmtNum } from '../../components/ui'
import { StepStageBanner, StepWizardFooter } from '../../components/StepWizard'
import { t, useLang } from '../../i18n'
import { safeExternalUrl } from '../../lib/safeUrl'
import { getStatusMeta } from './constants'
import { scoreTone, sourceLabel } from './helpers'
import type { LeadItem, RadarStep } from './types'
import type { LeadGrowthController } from './useLeadGrowthController'

export function Step5FunnelConversion({ ctx }: { ctx: LeadGrowthController }) {
  useLang()
  const {
    activeStep, funnelHighlightItems, funnelStages, handleStepChange, navigate,
    openHooksPanel, showDetails, stats, statusAction, wizardSteps,
  } = ctx
  const funnelColumns: TableColumn<LeadItem>[] = [
    {
      key: 'author',
      label: t('leadG.s5.colAuthor'),
      width: 170,
      shrink: true,
      render: (r) => {
        const name = r.author_name || r.nickname || r.author_uid || t('leadG.common.anonymous')
        const safePeerUrl = safeExternalUrl(r.peer_url)
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            {safePeerUrl ? (
              <a
                href={safePeerUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-source-link"
                style={{ fontSize: 13 }}
              >
                {name} ↗
              </a>
            ) : (
              <strong style={{ fontSize: 13 }}>{name}</strong>
            )}
            <div className="hstack" style={{ gap: 4, flexWrap: 'wrap' }}>
              {showDetails && <Badge tone={sourceLabel(r).tone}>{sourceLabel(r).label}</Badge>}
              {r.peer_ip_label && <span className="growth-ip-pill">📍 {r.peer_ip_label}</span>}
            </div>
          </div>
        )
      },
    },
    {
      key: 'intent',
      label: t('leadG.s5.colIntent'),
      width: 80,
      shrink: true,
      num: true,
      render: (r) => <Badge tone={scoreTone(r.intent_score ?? 60)}>{t('leadG.common.scorePts', { score: r.intent_score ?? 60 })}</Badge>,
    },
    {
      key: 'content',
      label: t('leadG.s5.colContent'),
      render: (r) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span className="clamp-2">{r.content || r.comment_text || '—'}</span>
          {safeExternalUrl(r.video_url) && (
            <div>
              <a
                href={safeExternalUrl(r.video_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-author-link"
                style={{ fontSize: 11.5 }}
              >
                🎬 {r.aweme_desc || r.video_title || r.aweme_id || t('leadG.s5.viewOrigVideo')} ↗
              </a>
            </div>
          )}
          {showDetails && r.matched_keywords?.length ? (
            <div className="growth-kw-chips">
              {r.matched_keywords.slice(0, 4).map((kw) => (
                <span key={kw} className="growth-kw-chip">
                  #{kw}
                </span>
              ))}
            </div>
          ) : null}
        </div>
      ),
    },
    {
      key: 'status',
      label: t('leadG.s5.colStage'),
      width: 110,
      shrink: true,
      render: (r) => {
        const meta = getStatusMeta(r.status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'updated_at',
      label: t('leadG.s5.colUpdated'),
      width: 100,
      shrink: true,
      render: (r) => <span className="hint">{ago(r.updated_at || r.replied_at || r.created_at)}</span>,
    },
    {
      key: 'actions',
      label: t('leadG.s5.colActions'),
      width: 210,
      shrink: true,
      render: (r) => (
        <div className="hstack" style={{ gap: 6 }}>
          <Button
            size="sm"
            kind="primary"
            onClick={() => navigate(`/interaction?tab=im${r.author_uid ? `&peer=${encodeURIComponent(r.author_uid)}` : ''}`)}
          >
            {t('leadG.common.goImShort')}
          </Button>
          {r.status !== 'converted' && (
            <Button size="sm" onClick={() => void statusAction.run(r.id, 'converted')} busy={statusAction.busy}>
              {t('leadG.common.markConvertedShort')}
            </Button>
          )}
        </div>
      ),
    },
  ]


  return (
              <>
                {showDetails ? (
                  <StepStageBanner
                    stepNumber={5}
                    title={t('leadG.s5.bannerTitle')}
                    subtitle={t('leadG.s5.bannerSub')}
                    actions={
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="ghost" onClick={openHooksPanel}>
                          {t('leadG.s5.optHooksBtn')}
                        </Button>
                        <Button size="sm" kind="primary" onClick={() => navigate('/interaction?tab=im')}>
                          {t('leadG.common.goImWorkbench')}
                        </Button>
                        <Button size="sm" onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}>
                          {t('leadG.common.goOutboundCenter')}
                        </Button>
                      </div>
                    }
                  />
                ) : null}

                <Stack>
                  <Card
                    title={showDetails ? t('leadG.s5.funnelTitlePro') : t('leadG.s5.funnelTitleSimple')}
                    subtitle={showDetails ? t('leadG.s5.funnelSubPro') : undefined}
                    actions={
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="primary" onClick={() => navigate('/interaction?tab=im')}>
                          {showDetails ? t('leadG.common.goImWorkbench') : t('leadG.common.goImWorkbenchSimple')}
                        </Button>
                        <Button size="sm" onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}>
                          {t('leadG.common.goOutboundCenter')}
                        </Button>
                      </div>
                    }
                  >
                    <div className="growth-funnel-grid">
                      {funnelStages.map((stage, idx) => {
                        const pct = stage.rate ?? (stats.total > 0 ? Math.round((stage.count / stats.total) * 100) : 0)
                        return (
                          <div key={stage.key} className="growth-funnel-step">
                            <div className="growth-funnel-top">
                              <span>
                                {showDetails ? t('leadG.s5.stageStepLabel', { n: idx + 1, label: stage.label }) : stage.label}
                              </span>
                              <span className="growth-funnel-rate">{pct}%</span>
                            </div>
                            <div className="growth-funnel-val">{fmtNum(stage.count)}</div>
                            <div className="growth-funnel-bar">
                              <div
                                className="growth-funnel-fill"
                                style={{
                                  width: `${Math.min(100, Math.max(4, pct))}%`,
                                  background: idx >= 3 ? 'var(--ok)' : undefined,
                                }}
                              />
                            </div>
                            {showDetails && <div className="hint">{stage.hint || t('leadG.s5.stageDefaultHint')}</div>}
                          </div>
                        )
                      })}
                    </div>
                  </Card>

                  <Card
                    title={
                      showDetails
                        ? t('leadG.s5.tableTitlePro', { n: funnelHighlightItems.length })
                        : t('leadG.s5.tableTitleSimple', { n: funnelHighlightItems.length })
                    }
                    subtitle={showDetails ? t('leadG.s5.tableSubPro') : t('leadG.s5.tableSubSimple')}
                  >
                    <Table<LeadItem>
                      columns={funnelColumns}
                      rows={funnelHighlightItems}
                      rowKey={(r, i) => r.id || String(i)}
                      empty={
                        <Empty
                          label={showDetails ? t('leadG.s5.emptyPro') : t('leadG.s5.emptySimple')}
                          hint={t('leadG.s5.emptyHint')}
                        />
                      }
                    />
                  </Card>
                </Stack>

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={t('leadG.s5.footerPending')}
                  readyHint={t('leadG.s5.footerReady', { dm: stats.dmInbound, conv: stats.converted })}
                  finishAction={
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Button size="sm" onClick={() => navigate('/interaction?tab=im')}>
                        {showDetails ? t('leadG.s5.finishImPro') : t('leadG.s5.finishImSimple')}
                      </Button>
                      <Button
                        size="sm"
                        kind="primary"
                        onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}
                      >
                        {t('leadG.s5.finishOutbound')}
                      </Button>
                    </div>
                  }
                />
              </>
  )
}
