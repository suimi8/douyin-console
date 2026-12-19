import { HelpTipPopover } from '../components/HelpTip'
import { StepWizardBar } from '../components/StepWizard'
import { Badge, Button, Page, Stack } from '../components/ui'
import { t, useLang } from '../i18n'
import { LeadGrowthHeader, LeadHeaderActions } from './lead-growth/LeadGrowthHeader'
import { LeadGrowthModals } from './lead-growth/LeadGrowthModals'
import { Step1TaskConfig } from './lead-growth/Step1TaskConfig'
import { Step2VideoDiscovery } from './lead-growth/Step2VideoDiscovery'
import { Step3LeadMining } from './lead-growth/Step3LeadMining'
import { Step4ReplyPublish } from './lead-growth/Step4ReplyPublish'
import { Step5FunnelConversion } from './lead-growth/Step5FunnelConversion'
import type { RadarStep } from './lead-growth/types'
import { useLeadGrowthController } from './lead-growth/useLeadGrowthController'
import '../styles/growth.css'

export default function LeadGrowthCenter(props?: { embedded?: boolean }) {
  useLang()
  const embedded = Boolean(props?.embedded)
  const ctx = useLeadGrowthController(embedded)
  const { activeStep, gates, handleStepChange, isGlobalCommentReady, navigate, showDetails, stageTopRef, wizardSteps } = ctx

  const innerContent = (
    <Stack gap={10}>
      <LeadGrowthHeader ctx={ctx} />
      <div ref={stageTopRef} className="wiz-shell">
        <StepWizardBar<RadarStep>
          title={showDetails ? t('leadG.center.wizTitlePro') : t('leadG.center.wizTitleSimple')}
          steps={wizardSteps}
          activeId={activeStep}
          onChange={handleStepChange}
          extra={
            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <HelpTipPopover
                size="sm"
                title={t('leadG.center.helpTitle')}
                items={[
                  t('leadG.center.help1'),
                  t('leadG.center.help2'),
                  t('leadG.center.help3'),
                  t('leadG.center.help4'),
                  t('leadG.center.help5'),
                ]}
              />
              {showDetails && (
                <Badge tone={gates.dry_run ? 'warn' : isGlobalCommentReady ? 'ok' : 'bad'}>
                  {gates.dry_run
                    ? t('leadG.center.gateDryRun')
                    : isGlobalCommentReady
                      ? t('leadG.center.gateLiveReady')
                      : !gates.allow_write
                        ? t('leadG.center.gateWriteLocked')
                        : t('leadG.center.gateCommentLocked')}
                </Badge>
              )}
              <Button size="sm" kind="ghost" onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}>
                {t('leadG.common.goOutbound')}
              </Button>
            </div>
          }
        />
        <div className="wiz-panel-stage">
          {activeStep === 'task' && <Step1TaskConfig ctx={ctx} />}
          {activeStep === 'videos' && <Step2VideoDiscovery ctx={ctx} />}
          {activeStep === 'leads' && <Step3LeadMining ctx={ctx} />}
          {activeStep === 'reply' && <Step4ReplyPublish ctx={ctx} />}
          {activeStep === 'funnel' && <Step5FunnelConversion ctx={ctx} />}
        </div>
      </div>
      <LeadGrowthModals ctx={ctx} />
    </Stack>
  )

  if (embedded) return innerContent
  return (
    <Page fullWidth title={showDetails ? t('leadG.center.pageTitlePro') : t('leadG.center.pageTitleSimple')} actions={<LeadHeaderActions ctx={ctx} />}>
      {innerContent}
    </Page>
  )
}
