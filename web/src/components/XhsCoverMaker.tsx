// 纯前端 Canvas 1080×1440 (3:4) 小红书爆款文字封面生成器。
// 无需外部付费生图 API，1 秒内渲染高颜值排版封面并上传至当前用户的租户隔离图库。

import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { t, useLang } from '../i18n'
import { toast } from './Toast'
import type { MediaAssetItem } from './MediaAssetLibrary'
import {
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from './StepWizard'
import { Badge, Button, Field, Input, Modal, Stack } from './ui'

type CoverStep = 'template' | 'text' | 'export'

const COVER_FLOW_KEY = 'creator.xhs_cover'

export interface CoverUploadResult {
  file_id: string
  url: string
  asset_id?: string
  asset_url?: string
  mime?: string
  width?: number
  height?: number
  size_bytes?: number
}

interface CoverTemplate {
  key: string
  name: string
  bg: string
  bg2?: string
  cardBg: string
  accent: string
  titleColor: string
  subColor: string
  badgeBg: string
  badgeColor: string
}

function getTemplates(): CoverTemplate[] {
  return [
  {
    key: 'cream',
    name: t('pubHub.cover.tpl.cream'),
    bg: '#fdf6ec',
    bg2: '#f7e9d7',
    cardBg: '#ffffff',
    accent: '#ff2442',
    titleColor: '#1f2937',
    subColor: '#6b7280',
    badgeBg: '#ff2442',
    badgeColor: '#ffffff',
  },
  {
    key: 'magazine',
    name: t('pubHub.cover.tpl.magazine'),
    bg: '#141418',
    bg2: '#23232c',
    cardBg: '#1e1e26',
    accent: '#ff2442',
    titleColor: '#ffffff',
    subColor: '#d1d5db',
    badgeBg: '#ff2442',
    badgeColor: '#ffffff',
  },
  {
    key: 'memo',
    name: t('pubHub.cover.tpl.memo'),
    bg: '#fffbeb',
    bg2: '#fef3c7',
    cardBg: '#ffffff',
    accent: '#d97706',
    titleColor: '#1e293b',
    subColor: '#475569',
    badgeBg: '#f59e0b',
    badgeColor: '#ffffff',
  },
  {
    key: 'gradient',
    name: t('pubHub.cover.tpl.gradient'),
    bg: '#312e81',
    bg2: '#7c3aed',
    cardBg: 'rgba(255,255,255,0.12)',
    accent: '#fde047',
    titleColor: '#ffffff',
    subColor: '#e0e7ff',
    badgeBg: '#fde047',
    badgeColor: '#1e1b4b',
  },
  {
    key: 'mint',
    name: t('pubHub.cover.tpl.mint'),
    bg: '#ecfdf5',
    bg2: '#d1fae5',
    cardBg: '#ffffff',
    accent: '#059669',
    titleColor: '#064e3b',
    subColor: '#047857',
    badgeBg: '#10b981',
    badgeColor: '#ffffff',
  },
  {
    key: 'rose',
    name: t('pubHub.cover.tpl.rose'),
    bg: '#fff1f2',
    bg2: '#ffe4e6',
    cardBg: '#ffffff',
    accent: '#e11d48',
    titleColor: '#881337',
    subColor: '#9f1239',
    badgeBg: '#e11d48',
    badgeColor: '#ffffff',
  },
]
}

function wrapCanvasLines(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
  maxLines: number,
): string[] {
  const clean = (text || '').trim()
  if (!clean) return []
  const lines: string[] = []
  for (const para of clean.split('\n')) {
    let cur = ''
    for (const ch of Array.from(para)) {
      const test = cur + ch
      if (ctx.measureText(test).width > maxWidth && cur) {
        lines.push(cur)
        cur = ch
        if (lines.length >= maxLines) return lines
      } else {
        cur = test
      }
    }
    if (cur) lines.push(cur)
    if (lines.length >= maxLines) return lines.slice(0, maxLines)
  }
  return lines.slice(0, maxLines)
}

function drawCover(
  canvas: HTMLCanvasElement,
  tpl: CoverTemplate,
  badge: string,
  headline: string,
  subtitle: string,
  footer: string,
  targetPlatform?: 'xiaohongshu' | 'douyin',
) {
  const W = 1080
  const H = 1440
  canvas.width = W
  canvas.height = H
  const ctx = canvas.getContext('2d')
  if (!ctx) return

  // 背景渐变
  const grad = ctx.createLinearGradient(0, 0, W, H)
  grad.addColorStop(0, tpl.bg)
  grad.addColorStop(1, tpl.bg2 || tpl.bg)
  ctx.fillStyle = grad
  ctx.fillRect(0, 0, W, H)

  // 装饰光晕圆
  ctx.save()
  ctx.globalAlpha = 0.14
  ctx.fillStyle = tpl.accent
  ctx.beginPath()
  ctx.arc(W - 120, 180, 260, 0, Math.PI * 2)
  ctx.fill()
  ctx.beginPath()
  ctx.arc(140, H - 160, 220, 0, Math.PI * 2)
  ctx.fill()
  ctx.restore()

  // 内卡片框
  const pad = 76
  const cardX = pad
  const cardY = 120
  const cardW = W - pad * 2
  const cardH = H - 240
  ctx.save()
  ctx.fillStyle = tpl.cardBg
  ctx.beginPath()
  ctx.roundRect(cardX, cardY, cardW, cardH, 44)
  ctx.fill()
  ctx.lineWidth = 4
  ctx.strokeStyle = tpl.accent
  ctx.globalAlpha = 0.25
  ctx.stroke()
  ctx.restore()

  // 顶部强调条
  ctx.fillStyle = tpl.accent
  ctx.beginPath()
  ctx.roundRect(cardX + 64, cardY + 64, 110, 14, 7)
  ctx.fill()

  // 角标胶囊
  const badgeText = (badge || t('pubHub.cover.defaultBadge')).trim().slice(0, 16)
  ctx.font = 'bold 38px "Microsoft YaHei", "PingFang SC", sans-serif'
  const bw = Math.min(cardW - 128, ctx.measureText(badgeText).width + 64)
  ctx.fillStyle = tpl.badgeBg
  ctx.beginPath()
  ctx.roundRect(cardX + 64, cardY + 118, bw, 70, 35)
  ctx.fill()
  ctx.fillStyle = tpl.badgeColor
  ctx.textBaseline = 'middle'
  ctx.fillText(badgeText, cardX + 96, cardY + 153)

  // 主标题大字
  ctx.fillStyle = tpl.titleColor
  ctx.font = '900 88px "Microsoft YaHei", "PingFang SC", sans-serif'
  ctx.textBaseline = 'top'
  const defaultHeadline = targetPlatform === 'douyin' ? t('pubHub.cover.defaultHeadDy') : t('pubHub.cover.defaultHeadXhs')
  const titleLines = wrapCanvasLines(
    ctx,
    headline || defaultHeadline,
    cardW - 128,
    4,
  )
  let y = cardY + 245
  for (const ln of titleLines) {
    ctx.fillText(ln, cardX + 64, y)
    y += 116
  }

  // 分割线
  y += 28
  ctx.fillStyle = tpl.accent
  ctx.globalAlpha = 0.35
  ctx.fillRect(cardX + 64, y, cardW - 128, 3)
  ctx.globalAlpha = 1
  y += 48

  // 副标题 / 核心要点
  ctx.fillStyle = tpl.subColor
  ctx.font = '500 44px "Microsoft YaHei", "PingFang SC", sans-serif'
  const subLines = wrapCanvasLines(
    ctx,
    subtitle || t('pubHub.cover.defaultSub'),
    cardW - 128,
    6,
  )
  for (const ln of subLines) {
    ctx.fillText(ln, cardX + 64, y)
    y += 72
  }

  // 底部落款
  const defaultFooter = targetPlatform === 'douyin' ? t('pubHub.cover.defaultFootDy') : t('pubHub.cover.defaultFootXhs')
  const foot = (footer || defaultFooter).trim().slice(0, 32)
  ctx.fillStyle = tpl.subColor
  ctx.globalAlpha = 0.78
  ctx.font = '500 34px "Microsoft YaHei", "PingFang SC", sans-serif'
  ctx.textBaseline = 'bottom'
  ctx.fillText(foot, cardX + 64, cardY + cardH - 56)
  ctx.globalAlpha = 1
}

export default function XhsCoverMaker(props: {
  open: boolean
  defaultTitle: string
  defaultSub: string
  defaultTag: string
  targetPlatform?: 'xiaohongshu' | 'douyin'
  onClose: () => void
  onCreated?: (item: CoverUploadResult) => void
  onCreatedAsset?: (asset: MediaAssetItem) => void
}) {
  const [lang] = useLang()
  const templates = getTemplates()
  const [flowMode, setFlowMode] = useStepFlowMode(COVER_FLOW_KEY, 'sequential')
  const [step, setStep] = useState<CoverStep>('template')
  const [tplKey, setTplKey] = useState('cream')
  const [badge, setBadge] = useState(() => props.defaultTag || t('pubHub.cover.defaultBadgeGuide'))
  const [headline, setHeadline] = useState(props.defaultTitle || '')
  const [subtitle, setSubtitle] = useState(props.defaultSub || '')
  const [footer, setFooter] = useState(() => t('pubHub.cover.defaultFootInput'))
  const [busy, setBusy] = useState(false)
  const [exportedOnce, setExportedOnce] = useState(false)
  const canvasRef = useRef<HTMLCanvasElement | null>(null)

  useEffect(() => {
    if (!props.open) return
    setStep('template')
    setExportedOnce(false)
    if (props.defaultTitle) setHeadline(props.defaultTitle)
    if (props.defaultSub) setSubtitle(props.defaultSub)
    if (props.defaultTag) setBadge(props.defaultTag)
  }, [props.open, props.defaultTitle, props.defaultSub, props.defaultTag])

  const tpl = templates.find((item) => item.key === tplKey) ?? templates[0]
  const hasHeadline = headline.trim().length > 0

  useEffect(() => {
    if (!props.open || !canvasRef.current) return
    drawCover(canvasRef.current, tpl, badge, headline, subtitle, footer, props.targetPlatform)
  }, [props.open, tpl, badge, headline, subtitle, footer, props.targetPlatform, lang])

  const steps = useMemo<WizardStepDef<CoverStep>[]>(
    () => [
      {
        id: 'template',
        title: t('pubHub.cover.step1Title'),
        desc: t('pubHub.cover.step1Desc', { name: tpl.name }),
        done: Boolean(tplKey),
        unlocked: true,
        badge: tpl.name,
      },
      {
        id: 'text',
        title: t('pubHub.cover.step2Title'),
        desc: hasHeadline ? t('pubHub.cover.step2DescCount', { n: headline.trim().length }) : t('pubHub.cover.step2DescEmpty'),
        done: hasHeadline,
        unlocked: Boolean(tplKey),
        lockReason: t('pubHub.cover.step1First'),
        badge: hasHeadline ? t('pubHub.cover.charsBadge', { n: headline.trim().length }) : t('pubHub.cover.pendingInput'),
      },
      {
        id: 'export',
        title: t('pubHub.cover.step3Title'),
        desc: exportedOnce ? t('pubHub.cover.exportedDesc') : t('pubHub.cover.step3DescPending'),
        done: Boolean(exportedOnce),
        unlocked: Boolean(tplKey && hasHeadline),
        lockReason: !tplKey ? t('pubHub.cover.step1First') : t('pubHub.cover.step2First'),
        badge: exportedOnce ? t('pubHub.cover.badgeExported') : hasHeadline ? t('pubHub.cover.badgeReadyExport') : t('pubHub.wiz.pendingPrereq'),
      },
    ],
    [tpl.name, tplKey, hasHeadline, headline, exportedOnce, lang],
  )

  const handleSaveCover = async () => {
    if (!headline.trim()) {
      toast.warn(t('pubHub.cover.step2First'))
      return
    }
    const cvs = canvasRef.current
    if (!cvs) return
    setBusy(true)
    try {
      const dataUrl = cvs.toDataURL('image/png')
      const b64 = dataUrl.includes(',') ? dataUrl.split(',')[1] : dataUrl
      if (props.targetPlatform === 'douyin' || props.onCreatedAsset) {
        const res = await api.post<{ ok?: boolean; item?: MediaAssetItem }>(
          '/api/media_assets/upload',
          {
            filename: `cover_${tpl.key}.png`,
            data_b64: b64,
            title: headline.trim().slice(0, 36) || t('pubHub.cover.textCoverTitle', { name: tpl.name }),
            tags: [props.targetPlatform === 'douyin' ? t('pubHub.cover.tagDouyin') : t('pubHub.cover.tagXhs'), t('pubHub.cover.tagTextCover')],
            source: props.targetPlatform === 'douyin' ? 'douyin_upload' : 'xhs_cover',
            source_platform: props.targetPlatform || 'xiaohongshu',
          },
          undefined,
          30000,
        )
        if (!res.item) throw new Error(t('pubHub.cover.saveFailed'))
        setExportedOnce(true)
        toast.success(t('pubHub.cover.savedToLib'))
        props.onCreatedAsset?.(res.item)
        props.onCreated?.({
          file_id: res.item.id,
          url: res.item.url,
          asset_id: res.item.id,
          asset_url: res.item.url,
          mime: res.item.mime,
          width: res.item.width,
          height: res.item.height,
          size_bytes: res.item.size_bytes,
        })
        props.onClose()
      } else {
        const res = await api.post<{ ok?: boolean; items?: CoverUploadResult[]; error?: string }>(
          '/api/platforms/xiaohongshu/media/upload',
          { filename: `xhs_cover_${tpl.key}.png`, data_b64: b64 },
          undefined,
          30000,
        )
        if (res.ok === false || !res.items?.[0]) {
          throw new Error(res.error || t('pubHub.cover.saveFailed'))
        }
        setExportedOnce(true)
        toast.success(t('pubHub.cover.savedToAlbum'))
        props.onCreated?.(res.items[0])
        props.onClose()
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : t('pubHub.cover.saveFailed'))
    } finally {
      setBusy(false)
    }
  }

  const pendingHint =
    step === 'template'
      ? t('pubHub.cover.pendingStep1')
      : step === 'text'
        ? t('pubHub.cover.pendingStep2')
        : !hasHeadline
          ? t('pubHub.cover.pendingStep3NoHead')
          : t('pubHub.cover.pendingStep3')

  const readyHint =
    step === 'template'
      ? t('pubHub.cover.readyStep1', { name: tpl.name })
      : step === 'text'
        ? t('pubHub.cover.readyStep2')
        : t('pubHub.cover.readyStep3')

  const targetLibLabel =
    props.targetPlatform === 'douyin' || props.onCreatedAsset
      ? t('pubHub.cover.targetLib')
      : t('pubHub.cover.targetXhsAlbum')

  return (
    <Modal
      open={props.open}
      width={780}
      title={
        props.targetPlatform === 'douyin'
          ? t('pubHub.cover.modalTitleDy')
          : t('pubHub.cover.modalTitleXhs')
      }
      onClose={props.onClose}
    >
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, alignItems: 'flex-start' }}>
        <div style={{ flex: '1 1 280px', minWidth: 0 }}>
        <Stack gap={10}>
          <StepWizardBar
            compact
            title={t('pubHub.cover.wizTitle')}
            steps={steps}
            activeId={step}
            onChange={setStep}
            flowKey={COVER_FLOW_KEY}
            mode={flowMode}
            onModeChange={setFlowMode}
          />

          {/* 第 1 步：选择封面版式 */}
          {step === 'template' && (
            <Stack gap={10}>
              <Field
                label={t('pubHub.cover.tplLabel')}
                hint={t('pubHub.cover.tplHint')}
              >
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {templates.map((item) => (
                    <button
                      key={item.key}
                      type="button"
                      onClick={() => setTplKey(item.key)}
                      style={{
                        padding: '7px 12px',
                        borderRadius: 9,
                        fontSize: 12.5,
                        cursor: 'pointer',
                        fontWeight: tplKey === item.key ? 700 : 500,
                        border: tplKey === item.key ? `2px solid ${item.accent}` : '1px solid var(--line)',
                        background: item.bg,
                        color: item.titleColor,
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 6,
                      }}
                    >
                      <span
                        style={{
                          width: 10,
                          height: 10,
                          borderRadius: '50%',
                          background: item.accent,
                          display: 'inline-block',
                        }}
                      />
                      <span>{item.name}</span>
                    </button>
                  ))}
                </div>
              </Field>
            </Stack>
          )}

          {/* 第 2 步：编辑封面大字与角标 */}
          {step === 'text' && (
            <Stack gap={10}>
              <Field label={t('pubHub.cover.badgeLabel')}>
                <Input value={badge} onChange={setBadge} placeholder={t('pubHub.cover.defaultBadgeGuide')} />
              </Field>

              <Field label={t('pubHub.cover.headlineLabel')}>
                <Input value={headline} onChange={setHeadline} placeholder={t('pubHub.cover.headlinePh')} />
              </Field>

              <Field label={t('pubHub.cover.subLabel')}>
                <Input value={subtitle} onChange={setSubtitle} placeholder={t('pubHub.cover.subPh')} />
              </Field>

              <Field label={t('pubHub.cover.footLabel')}>
                <Input value={footer} onChange={setFooter} placeholder={t('pubHub.cover.defaultFootInput')} />
              </Field>
            </Stack>
          )}

          {/* 第 3 步：核对预览并导出入库 */}
          {step === 'export' && (
            <Stack gap={10}>
              {!hasHeadline && (
                <div
                  className="hstack"
                  style={{
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 8,
                    padding: '8px 10px',
                    borderRadius: 9,
                    background: 'rgba(245,158,11,0.09)',
                    border: '1px solid rgba(245,158,11,0.35)',
                    fontSize: 12,
                  }}
                >
                  <span>{t('pubHub.cover.warnNoHead')}</span>
                  <Button size="sm" kind="primary" onClick={() => setStep('text')}>
                    {t('pubHub.cover.backStep2')}
                  </Button>
                </div>
              )}

              <div
                style={{
                  padding: '10px 12px',
                  borderRadius: 10,
                  background: 'var(--bg2)',
                  border: '1px solid var(--line)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                  fontSize: 12.5,
                }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                  <strong>{t('pubHub.cover.checklistTitle')}</strong>
                  <Badge tone="info">{tpl.name}</Badge>
                </div>
                <div>
                  <span className="muted">{t('pubHub.cover.specLabel')}</span>
                  <span>{t('pubHub.cover.specVal')}</span>
                </div>
                <div>
                  <span className="muted">{t('pubHub.cover.destLabel')}</span>
                  <span>{targetLibLabel}</span>
                </div>
                <div>
                  <span className="muted">{t('pubHub.cover.badgeRow')}</span>
                  <span>{badge.trim() || t('pubHub.cover.defaultBadge')}</span>
                </div>
                <div>
                  <span className="muted">{t('pubHub.cover.headRow')}</span>
                  <strong>{headline.trim() || t('pubHub.cover.notFilled')}</strong>
                </div>
                <div>
                  <span className="muted">{t('pubHub.cover.subRow')}</span>
                  <span>{subtitle.trim() || t('pubHub.cover.useDefaultCopy')}</span>
                </div>
                <div>
                  <span className="muted">{t('pubHub.cover.footRow')}</span>
                  <span>{footer.trim() || t('pubHub.cover.useDefaultFoot')}</span>
                </div>
              </div>

              <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8 }}>
                <Button size="sm" kind="ghost" onClick={props.onClose}>
                  {t('pubHub.cover.cancel')}
                </Button>
                <Button
                  size="sm"
                  kind="primary"
                  busy={busy}
                  disabled={!hasHeadline}
                  onClick={() => void handleSaveCover()}
                >
                  {t('pubHub.cover.exportBtn')}
                </Button>
              </div>
            </Stack>
          )}

          <StepWizardFooter
            steps={steps}
            activeId={step}
            onChange={setStep}
            flowKey={COVER_FLOW_KEY}
            mode={flowMode}
            pendingHint={pendingHint}
            readyHint={readyHint}
            finishAction={
              <Button size="sm" kind="ghost" onClick={props.onClose}>
                {t('pubHub.cover.closeWin')}
              </Button>
            }
          />
        </Stack>
        </div>

        <div style={{ flex: '0 0 216px', maxWidth: '100%', marginInline: 'auto', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
          <Badge tone="info">{t('pubHub.cover.livePreview')}</Badge>
          <canvas
            ref={canvasRef}
            style={{
              width: 204,
              height: 272,
              borderRadius: 12,
              border: '1px solid var(--line)',
              boxShadow: '0 6px 18px rgba(0,0,0,0.12)',
              display: 'block',
            }}
          />
          <span className="muted" style={{ fontSize: 11.5 }}>
            {t('pubHub.cover.currentTpl', { name: tpl.name })}
          </span>
        </div>
      </div>
    </Modal>
  )
}
