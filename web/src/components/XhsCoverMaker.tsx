// 纯前端 Canvas 1080×1440 (3:4) 小红书爆款文字封面生成器。
// 无需外部付费生图 API，1 秒内渲染高颜值排版封面并上传至当前用户的租户隔离图库。

import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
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

const TEMPLATES: CoverTemplate[] = [
  {
    key: 'cream',
    name: '奶油极简',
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
    name: '杂志红黑',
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
    name: '便签干货',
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
    name: '高级紫霞',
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
    name: '清新薄荷',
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
    name: '小红书粉',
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
  const badgeText = (badge || '干货收藏').trim().slice(0, 16)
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
  const titleLines = wrapCanvasLines(
    ctx,
    headline || '小红书爆款封面标题',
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
    subtitle || '看完直接抄作业 · 建议先点赞收藏',
    cardW - 128,
    6,
  )
  for (const ln of subLines) {
    ctx.fillText(ln, cardX + 64, y)
    y += 72
  }

  // 底部落款
  const foot = (footer || '小红书干货笔记 · 建议收藏').trim().slice(0, 32)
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
  const [flowMode, setFlowMode] = useStepFlowMode(COVER_FLOW_KEY, 'sequential')
  const [step, setStep] = useState<CoverStep>('template')
  const [tplKey, setTplKey] = useState('cream')
  const [badge, setBadge] = useState(props.defaultTag || '保姆级干货')
  const [headline, setHeadline] = useState(props.defaultTitle || '')
  const [subtitle, setSubtitle] = useState(props.defaultSub || '')
  const [footer, setFooter] = useState('建议点赞收藏 · 随时翻看')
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

  const tpl = TEMPLATES.find((t) => t.key === tplKey) ?? TEMPLATES[0]
  const hasHeadline = headline.trim().length > 0

  useEffect(() => {
    if (!props.open || !canvasRef.current) return
    drawCover(canvasRef.current, tpl, badge, headline, subtitle, footer)
  }, [props.open, tpl, badge, headline, subtitle, footer])

  const steps = useMemo<WizardStepDef<CoverStep>[]>(
    () => [
      {
        id: 'template',
        title: '选择封面版式',
        desc: `当前：${tpl.name}`,
        done: Boolean(tplKey),
        unlocked: true,
        badge: tpl.name,
      },
      {
        id: 'text',
        title: '编辑封面大字与角标',
        desc: hasHeadline ? `主标题 ${headline.trim().length} 字` : '填写主标题、角标与副标题',
        done: hasHeadline,
        unlocked: Boolean(tplKey),
        lockReason: '请先在第 1 步选择封面版式',
        badge: hasHeadline ? `${headline.trim().length}字` : '待填写',
      },
      {
        id: 'export',
        title: '核对预览并导出入库',
        desc: exportedOnce ? '已导出入库' : '核对 1080×1440 预览后导出',
        done: Boolean(exportedOnce),
        unlocked: Boolean(tplKey && hasHeadline),
        lockReason: !tplKey ? '请先在第 1 步选择封面版式' : '请先在第 2 步填写封面主标题',
        badge: exportedOnce ? '已导出' : hasHeadline ? '可导出' : '待前置',
      },
    ],
    [tpl.name, tplKey, hasHeadline, headline, exportedOnce],
  )

  const handleSaveCover = async () => {
    if (!headline.trim()) {
      toast.warn('请先在第 2 步填写封面主标题')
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
            title: headline.trim().slice(0, 36) || `文字封面 (${tpl.name})`,
            tags: [props.targetPlatform === 'douyin' ? '抖音' : '小红书', '文字封面'],
            source: props.targetPlatform === 'douyin' ? 'douyin_upload' : 'xhs_cover',
            source_platform: props.targetPlatform || 'xiaohongshu',
          },
          undefined,
          30000,
        )
        if (!res.item) throw new Error('保存封面失败')
        setExportedOnce(true)
        toast.success('已生成 1080×1440 高清文字封面并存入统一素材库')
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
          throw new Error(res.error || '保存封面失败')
        }
        setExportedOnce(true)
        toast.success('已生成 1080×1440 高清文字封面并加入图集（已同步素材库）')
        props.onCreated?.(res.items[0])
        props.onClose()
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存封面失败')
    } finally {
      setBusy(false)
    }
  }

  const pendingHint =
    step === 'template'
      ? '请任选一套 3:4 爆款封面版式'
      : step === 'text'
        ? '请填写封面主标题（建议 8~20 字）后再进入导出确认'
        : !hasHeadline
          ? '请先返回第 2 步填写封面主标题'
          : '核对右侧实时渲染效果后，点击「✨ 生成并插入图集（1080×1440）」'

  const readyHint =
    step === 'template'
      ? `已选「${tpl.name}」版式，点击进入第 2 步编辑封面文字`
      : step === 'text'
        ? '封面大字与角标已就绪，点击进入第 3 步核对预览并导出入库'
        : '封面已成功导出并写入素材库'

  const targetLibLabel =
    props.targetPlatform === 'douyin' || props.onCreatedAsset
      ? '全平台统一素材库（PNG 1080×1440）'
      : '小红书图集 + 全平台统一素材库（PNG 1080×1440）'

  return (
    <Modal
      open={props.open}
      width={780}
      title={
        props.targetPlatform === 'douyin'
          ? '🎨 一键生成 3:4 抖音封面 / 图文首图（零 API 成本）'
          : '🎨 一键生成 3:4 小红书文字封面卡片（零 API 成本）'
      }
      onClose={props.onClose}
    >
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(280px, 1fr) 216px', gap: 16, alignItems: 'start' }}>
        <Stack gap={10}>
          <StepWizardBar
            compact
            title="封面制作 3 步向导"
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
                label="选择封面模板（6 套高点击 3:4 版式，右侧实时预览）"
                hint="点击不同色卡可实时查看右侧 1080×1440 渲染效果"
              >
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {TEMPLATES.map((t) => (
                    <button
                      key={t.key}
                      type="button"
                      onClick={() => setTplKey(t.key)}
                      style={{
                        padding: '7px 12px',
                        borderRadius: 9,
                        fontSize: 12.5,
                        cursor: 'pointer',
                        fontWeight: tplKey === t.key ? 700 : 500,
                        border: tplKey === t.key ? `2px solid ${t.accent}` : '1px solid var(--line)',
                        background: t.bg,
                        color: t.titleColor,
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
                          background: t.accent,
                          display: 'inline-block',
                        }}
                      />
                      <span>{t.name}</span>
                    </button>
                  ))}
                </div>
              </Field>
            </Stack>
          )}

          {/* 第 2 步：编辑封面大字与角标 */}
          {step === 'text' && (
            <Stack gap={10}>
              <Field label="顶部角标（如：保姆攻略 / 避坑指南 / 亲测好用）">
                <Input value={badge} onChange={setBadge} placeholder="保姆级干货" />
              </Field>

              <Field label="封面主标题 *（建议 8~20 字，支持回车换行）">
                <Input value={headline} onChange={setHeadline} placeholder="输入吸睛大字标题..." />
              </Field>

              <Field label="副标题 / 核心要点">
                <Input value={subtitle} onChange={setSubtitle} placeholder="3 个核心技巧，看完少走弯路..." />
              </Field>

              <Field label="底部小字落款">
                <Input value={footer} onChange={setFooter} placeholder="建议点赞收藏 · 随时翻看" />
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
                  <span>⚠️ 前置提醒：尚未填写封面主标题，请先补充主标题后再导出入库。</span>
                  <Button size="sm" kind="primary" onClick={() => setStep('text')}>
                    返回第 2 步填写主标题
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
                  <strong>1080×1440 PNG 导出核对清单</strong>
                  <Badge tone="info">{tpl.name}</Badge>
                </div>
                <div>
                  <span className="muted">导出规格：</span>
                  <span>1080 × 1440 px（3:4 高清 PNG）</span>
                </div>
                <div>
                  <span className="muted">入库位置：</span>
                  <span>{targetLibLabel}</span>
                </div>
                <div>
                  <span className="muted">顶部角标：</span>
                  <span>{badge.trim() || '干货收藏'}</span>
                </div>
                <div>
                  <span className="muted">封面主标题：</span>
                  <strong>{headline.trim() || '（未填写）'}</strong>
                </div>
                <div>
                  <span className="muted">副标题要点：</span>
                  <span>{subtitle.trim() || '（使用默认文案）'}</span>
                </div>
                <div>
                  <span className="muted">底部落款：</span>
                  <span>{footer.trim() || '（使用默认落款）'}</span>
                </div>
              </div>

              <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8 }}>
                <Button size="sm" kind="ghost" onClick={props.onClose}>
                  取消
                </Button>
                <Button
                  size="sm"
                  kind="primary"
                  busy={busy}
                  disabled={!hasHeadline}
                  onClick={() => void handleSaveCover()}
                >
                  ✨ 生成并插入图集（1080×1440）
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
                关闭窗口
              </Button>
            }
          />
        </Stack>

        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
          <Badge tone="info">3:4 实时渲染预览 · 1080×1440</Badge>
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
            当前版式：{tpl.name}
          </span>
        </div>
      </div>
    </Modal>
  )
}
