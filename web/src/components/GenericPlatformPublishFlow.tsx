// 通用多平台 4 步发布标准流程组件（用于 B站 / 快手 / 视频号及任意新增扩展平台）。
//
// 严格沿用与抖音、小红书完全一致的 4 步前置门禁（账号与形态 → 媒体素材 → 文案与合规 → 配置与发布），
// 支持调用 Muse 一键生成图文/视频、从全平台统一素材库选用素材、服务端前置全检与标准发布包导出。

import { useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import type { Account, PlatformSpec } from '../types'
import { useMediaUpload } from '../MediaUploadContext'
import { toast } from './Toast'
import {
  MediaAssetPickerModal,
  MediaAuthPreview,
  fmtBytes,
  type MediaAssetItem,
} from './MediaAssetLibrary'
import MuseOneClickCard from './MuseOneClickCard'
import { PublishFlowShell, type PublishFlowStepId } from './PublishFlowWizard'
import {
  Badge,
  Button,
  Card,
  Empty,
  Field,
  Input,
  Select,
  Stack,
  Textarea,
} from './ui'

interface PlatformRule {
  platform_id: string
  name: string
  publish_types: string[]
  title_max_len: number
  content_max_len: number
  max_images: number
  max_tags: number
  visibility_options: string[]
  schedule_hint: string
  supports_direct_submit: boolean
}

const DEFAULT_STYLES = [
  { value: '爆款干货拆解', label: '爆款干货拆解' },
  { value: '真实测评体验', label: '真实测评体验' },
  { value: '轻松日常记录', label: '轻松日常记录' },
  { value: '知识科普教程', label: '知识科普教程' },
]

export default function GenericPlatformPublishFlow(props: {
  platform: PlatformSpec
  accounts: Account[]
  activeAccount: Account | null
  onSelectAccount: (id: string) => void
}) {
  const { platform, accounts, activeAccount, onSelectAccount } = props
  const navigate = useNavigate()

  const [flowStep, setFlowStep] = useState<PublishFlowStepId>('account')
  const [publishType, setPublishType] = useState<'video' | 'image_text'>('video')
  const [rule, setRule] = useState<PlatformRule>({
    platform_id: platform.platform_id,
    name: platform.name,
    publish_types: ['video', 'image_text'],
    title_max_len: platform.platform_id === 'bilibili' ? 80 : 50,
    content_max_len: 1500,
    max_images: 9,
    max_tags: 10,
    visibility_options: ['公开可见', '仅自己可见'],
    schedule_hint: '北京时间 2 小时后 ~ 14 天内',
    supports_direct_submit: false,
  })

  const [selectedMedia, setSelectedMedia] = useState<MediaAssetItem[]>([])
  const [coverAsset, setCoverAsset] = useState<MediaAssetItem | null>(null)
  const [museVideoRendering, setMuseVideoRendering] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [coverPickerOpen, setCoverPickerOpen] = useState(false)
  const { enqueueUploads, activeCount: bgUploadCount, setTrayOpen, setTrayMinimized } = useMediaUpload()

  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [tags, setTags] = useState<string[]>([])
  const [tagInput, setTagInput] = useState('')
  const [complianceScore, setComplianceScore] = useState<number | null>(null)
  const [complianceLevel, setComplianceLevel] = useState<string>('safe')
  const [complianceBusy, setComplianceBusy] = useState(false)

  const [visibility, setVisibility] = useState('公开可见')
  const [scheduleEnabled, setScheduleEnabled] = useState(false)
  const [scheduleAt, setScheduleAt] = useState('')
  const [preflightBusy, setPreflightBusy] = useState(false)

  const fileInputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    api
      .get<{ ok: boolean; rule?: PlatformRule }>('/api/publish/schema', { platform: platform.platform_id })
      .then((r) => {
        if (r.rule) {
          setRule(r.rule)
          if (r.rule.visibility_options?.length) setVisibility((prev) => prev || r.rule!.visibility_options[0])
        }
      })
      .catch(() => {})
  }, [platform.platform_id])

  const accountReady = Boolean(activeAccount)
  const mediaReady = useMemo(() => {
    if (museVideoRendering) return false
    if (publishType === 'video') return selectedMedia.length === 1 && selectedMedia[0].kind === 'video'
    return selectedMedia.length >= 1 && selectedMedia.every((m) => m.kind === 'image')
  }, [museVideoRendering, publishType, selectedMedia])

  const copyHasText = Boolean(title.trim() || content.trim())
  const copyReady = copyHasText && title.length <= rule.title_max_len && complianceLevel !== 'danger'

  const scheduleCheck = useMemo(() => {
    if (!scheduleEnabled) return { ok: true, msg: '' }
    const ts = Date.parse(scheduleAt)
    if (!scheduleAt || Number.isNaN(ts)) return { ok: false, msg: '请选择合法的定时发布时间' }
    const diff = ts - Date.now()
    if (diff < 2 * 3600 * 1000) return { ok: false, msg: '定时发布时间须至少在当前时间 2 小时之后' }
    if (diff > 14 * 86400 * 1000) return { ok: false, msg: '定时发布时间不能超过 14 天' }
    return { ok: true, msg: '' }
  }, [scheduleEnabled, scheduleAt])

  const gate = useMemo(
    () => ({
      platformName: platform.name,
      publishTypeLabel: publishType === 'video' ? '视频作品' : '图文动态',
      accountReady,
      accountBadge: activeAccount?.label || activeAccount?.account_id || '已就绪',
      accountMissingReason: `尚未绑定${platform.name}账号，请前往「个人管理面板 → 托管账号 → ${platform.name}」完成登录`,
      mediaReady,
      mediaBadge:
        selectedMedia[0]?.kind === 'video'
          ? `视频已就绪${coverAsset ? ' + 封面' : ''}`
          : selectedMedia.length > 0
            ? `${selectedMedia.length} 张图`
            : undefined,
      mediaMissingReason: museVideoRendering
        ? 'Muse 正在渲染视频，请等待渲染完成后自动进入下一步'
        : publishType === 'video'
          ? '请先准备 1 段视频素材（全平台素材库 / 本地上传 / Muse 一键生视频）'
          : '请至少准备 1 张图片素材（全平台素材库 / 本地上传 / Muse 一键图文）',
      copyReady,
      copyBadge: complianceScore !== null ? `合规 ${complianceScore}分` : `${title.length || content.length}字`,
      copyMissingReason: !copyHasText
        ? '请填写作品标题或正文描述'
        : title.length > rule.title_max_len
          ? `${platform.name}标题不能超过 ${rule.title_max_len} 字`
          : '文案检出高危违禁词，请修改后再进入第 4 步',
      scheduleReady: scheduleCheck.ok,
      scheduleMissingReason: scheduleCheck.msg,
    }),
    [
      platform.name,
      publishType,
      accountReady,
      activeAccount,
      mediaReady,
      selectedMedia,
      coverAsset,
      museVideoRendering,
      copyReady,
      complianceScore,
      title.length,
      content.length,
      copyHasText,
      rule.title_max_len,
      scheduleCheck,
    ],
  )

  const handleUploadLocal = (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || [])
    e.target.value = ''
    if (files.length === 0) return
    enqueueUploads(files, {
      source: 'manual',
      sourcePlatform: platform.platform_id,
      tags: [platform.name],
      restrictKind: publishType === 'video' ? 'video' : 'image',
      onAssetReady: (asset) => {
        if (publishType === 'video') {
          if (asset.kind === 'video') setSelectedMedia([asset])
        } else if (asset.kind === 'image') {
          setSelectedMedia((prev) =>
            prev.some((x) => x.id === asset.id) ? prev : [...prev, asset].slice(0, rule.max_images),
          )
        }
      },
    })
  }

  const addTag = () => {
    const clean = tagInput.trim().replace(/^#+/, '')
    if (!clean || tags.includes(clean)) {
      setTagInput('')
      return
    }
    if (tags.length >= rule.max_tags) {
      toast.warn(`${platform.name}最多添加 ${rule.max_tags} 个标签`)
      return
    }
    setTags((prev) => [...prev, clean])
    setTagInput('')
  }

  const handleTagKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      addTag()
    }
  }

  const handleCheckCompliance = async () => {
    setComplianceBusy(true)
    try {
      const r = await api.post<{
        compliance?: { score?: number; level?: string; hit_count?: number }
      }>('/api/publish/preflight', {
        platform: platform.platform_id,
        publish_type: publishType,
        account_id: activeAccount?.account_id || '',
        media_refs: selectedMedia.map((m) => m.id),
        cover_ref: coverAsset?.id || '',
        title: title.trim(),
        content: content.trim(),
        tags,
        visibility,
        schedule_at: scheduleEnabled ? scheduleAt : '',
      })
      const sc = r.compliance?.score ?? 100
      const lv = r.compliance?.level ?? 'safe'
      setComplianceScore(sc)
      setComplianceLevel(lv)
      if (lv === 'safe') toast.success(`合规体检满分 (${sc} 分)`)
      else toast.warn(`合规分 ${sc} 分，请修改风险词汇后再发布`)
    } catch (e) {
      toast.warn(e instanceof Error ? e.message : '合规体检失败')
    } finally {
      setComplianceBusy(false)
    }
  }

  const handleExportVerifiedBundle = async () => {
    setPreflightBusy(true)
    try {
      const pf = await api.post<{ ok: boolean; can_publish: boolean; steps: Array<{ index: number; issues: string[]; done: boolean }> }>(
        '/api/publish/preflight',
        {
          platform: platform.platform_id,
          publish_type: publishType,
          account_id: activeAccount?.account_id || '',
          media_refs: selectedMedia.map((m) => m.id),
          cover_ref: coverAsset?.id || '',
          title: title.trim(),
          content: content.trim(),
          tags,
          visibility,
          schedule_at: scheduleEnabled ? scheduleAt : '',
        },
      )
      if (!pf.can_publish) {
        const blk = pf.steps.find((s) => !s.done)
        toast.warn(blk?.issues?.[0] || '前置校验未通过，请补齐条件后再提交')
        return
      }
      const bundle = {
        platform: platform.platform_id,
        platform_name: platform.name,
        account_id: activeAccount?.account_id || '',
        publish_type: publishType,
        title: title.trim(),
        content: content.trim(),
        tags,
        media_assets: selectedMedia.map((m) => ({ id: m.id, url: m.url, kind: m.kind, title: m.title })),
        cover_asset: coverAsset ? { id: coverAsset.id, url: coverAsset.url } : null,
        visibility,
        schedule_at: scheduleEnabled ? scheduleAt : '',
        preflight_verified: true,
        exported_at: new Date().toISOString(),
      }
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json;charset=utf-8' })
      const u = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = u
      a.download = `${platform.platform_id}_${publishType}_ready_${Date.now()}.json`
      a.click()
      URL.revokeObjectURL(u)
      toast.success(`已通过服务端 4 步全检并导出「${platform.name}」标准发布包 JSON！`)
    } catch (e) {
      toast.warn(e instanceof Error ? e.message : '校验失败')
    } finally {
      setPreflightBusy(false)
    }
  }

  return (
    <Stack gap={12}>
      <PublishFlowShell
        gate={gate}
        activeStep={flowStep}
        onStepChange={setFlowStep}
        preflightPayload={{
          platform: platform.platform_id,
          publish_type: publishType,
          account_id: activeAccount?.account_id || '',
          media_refs: selectedMedia.map((m) => m.id),
          cover_ref: coverAsset?.id || '',
          title: title.trim(),
          content: content.trim(),
          tags,
          visibility,
          schedule_at: scheduleEnabled ? scheduleAt : '',
        }}
        finishAction={
          <Button
            size="sm"
            kind="primary"
            busy={preflightBusy}
            disabled={!accountReady || !mediaReady || !copyReady || !scheduleCheck.ok}
            onClick={() => void handleExportVerifiedBundle()}
          >
            ✅ 全检通过 · 导出 {platform.name} 标准发布包
          </Button>
        }
      >
        {/* 第 1 步：账号与发布形态 */}
        {flowStep === 'account' && (
          <Stack gap={12}>
            <Card
              title={`① 选择${platform.name}发布账号`}
              subtitle="所有平台账号登录与管理统一位于「个人管理面板 → 托管账号」，此处仅选择已绑定账号"
              actions={
                accounts.length === 0 ? (
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => navigate(`/user/accounts/${encodeURIComponent(platform.platform_id)}`)}
                  >
                    前往个人中心「托管账号 → {platform.name}」登录 →
                  </Button>
                ) : undefined
              }
            >
              {accounts.length > 0 ? (
                <div className="hstack" style={{ gap: 10, flexWrap: 'wrap' }}>
                  <div style={{ minWidth: 220 }}>
                    <Select
                      value={activeAccount?.account_id || ''}
                      onChange={onSelectAccount}
                      options={accounts.map((a) => ({
                        value: a.account_id,
                        label: `${a.label || a.account_id}${a.is_default ? ' (默认)' : ''}`,
                      }))}
                    />
                  </div>
                  <Badge tone="ok">✓ 本平台账号已就绪</Badge>
                </div>
              ) : (
                <Empty
                  label={`尚未绑定任何${platform.name}账号`}
                  hint={`请前往「个人管理面板 → 托管账号 → ${platform.name}」完成登录后返回，自动解锁后续发布步骤。`}
                />
              )}
            </Card>

            <Card title="② 选择发布形态">
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
                {(
                  [
                    { k: 'video' as const, icon: '🎬', t: '发布视频', d: '单段 MP4/MOV/WebM（≤200MB）+ 可选封面' },
                    { k: 'image_text' as const, icon: '🖼', t: '发布图文动态', d: `1~${rule.max_images} 张高清图片` },
                  ]
                ).map((item) => {
                  const active = publishType === item.k
                  return (
                    <button
                      key={item.k}
                      type="button"
                      onClick={() => {
                        setPublishType(item.k)
                        setSelectedMedia((prev) =>
                          item.k === 'video'
                            ? prev.filter((m) => m.kind === 'video').slice(0, 1)
                            : prev.filter((m) => m.kind === 'image').slice(0, rule.max_images),
                        )
                      }}
                      style={{
                        textAlign: 'left',
                        padding: '12px 14px',
                        borderRadius: 12,
                        border: active ? `2px solid ${platform.color || '#6366f1'}` : '1px solid var(--line)',
                        background: active ? 'rgba(99,102,241,0.08)' : 'var(--bg2)',
                        color: 'var(--fg)',
                        cursor: 'pointer',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 4,
                      }}
                    >
                      <div className="hstack" style={{ gap: 6 }}>
                        <span>{item.icon}</span>
                        <strong>{item.t}</strong>
                        {active && <Badge tone="info">当前</Badge>}
                      </div>
                      <span className="muted" style={{ fontSize: 12 }}>{item.d}</span>
                    </button>
                  )
                })}
              </div>
            </Card>
          </Stack>
        )}

        {/* 第 2 步：准备媒体素材 */}
        {/* Muse 一键生成卡片常驻挂载（切步/切Tab 不销毁、后台视频渲染轮询不中断） */}
        <div style={{ display: flowStep === 'media' ? 'block' : 'none' }}>
          <MuseOneClickCard
            platform="douyin"
            defaultMode={publishType === 'image_text' ? 'image_text' : 'video'}
            styleOptions={DEFAULT_STYLES}
            onVideoRenderingChange={setMuseVideoRendering}
            onImageTextReady={(bundle) => {
              setPublishType('image_text')
              setTitle(bundle.title.slice(0, rule.title_max_len))
              setContent(bundle.content)
              setTags(bundle.tags.slice(0, rule.max_tags))
              setSelectedMedia((bundle.assets || []).slice(0, rule.max_images))
            }}
            onVideoStarted={(bundle) => {
              setPublishType('video')
              setTitle(bundle.title.slice(0, rule.title_max_len))
              setContent(bundle.content)
              setTags(bundle.tags.slice(0, rule.max_tags))
              if (bundle.cover_asset) setCoverAsset(bundle.cover_asset)
            }}
            onVideoReady={(asset) => {
              setPublishType('video')
              setSelectedMedia([asset])
            }}
          />
        </div>

        {flowStep === 'media' && (
          <Stack gap={12}>
            <Card
              title={publishType === 'video' ? `视频素材（${selectedMedia.length}/1）` : `图文素材（${selectedMedia.length}/${rule.max_images}）`}
              subtitle="与小红书、抖音、Muse 共用同一个租户隔离媒体素材库"
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple={publishType !== 'video'}
                    accept={
                      publishType === 'video'
                        ? 'video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm'
                        : 'image/png,image/jpeg,image/webp,image/gif'
                    }
                    style={{ display: 'none' }}
                    onChange={handleUploadLocal}
                  />
                  <Button size="sm" kind="primary" onClick={() => setPickerOpen(true)}>
                    📦 从全平台素材库选用
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => fileInputRef.current?.click()}>
                    📤 本地上传（后台异步）
                  </Button>
                  {bgUploadCount > 0 && (
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => {
                        setTrayOpen(true)
                        setTrayMinimized(false)
                      }}
                    >
                      ⏳ 后台上传中 ({bgUploadCount})
                    </Button>
                  )}
                </div>
              }
            >
              <Stack gap={10}>
                {selectedMedia.length === 0 ? (
                  <Empty label="尚未选入媒体素材" hint="从全平台素材库选用、本地上传或使用上方 Muse 一键生成后自动解锁第 3 步。" />
                ) : selectedMedia[0].kind === 'video' ? (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <MediaAuthPreview
                      kind="video"
                      src={selectedMedia[0].url}
                      controls
                      style={{ width: '100%', maxHeight: 320, borderRadius: 10, display: 'block' }}
                    />
                    <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                      <div className="hstack" style={{ gap: 6 }}>
                        <strong>{selectedMedia[0].title || selectedMedia[0].id}</strong>
                        <Badge tone="info">{fmtBytes(selectedMedia[0].size_bytes)}</Badge>
                      </div>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Button size="sm" kind="ghost" onClick={() => setCoverPickerOpen(true)}>
                          🖼 {coverAsset ? `封面: ${coverAsset.title.slice(0, 12)}` : '选视频封面'}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => setSelectedMedia([])}>移除</Button>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(110px, 1fr))', gap: 8 }}>
                    {selectedMedia.map((m, idx) => (
                      <div key={m.id} style={{ borderRadius: 10, overflow: 'hidden', border: '1px solid var(--line)' }}>
                        <MediaAuthPreview
                          kind="image"
                          src={m.url}
                          alt={m.title}
                          style={{ width: '100%', aspectRatio: '3 / 4', objectFit: 'cover', display: 'block' }}
                        />
                        <div style={{ padding: 4, textAlign: 'center' }}>
                          <Button size="sm" kind="ghost" onClick={() => setSelectedMedia((p) => p.filter((_, i) => i !== idx))}>
                            移除
                          </Button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </Stack>
            </Card>
          </Stack>
        )}

        {/* 第 3 步：完善文案与合规 */}
        {flowStep === 'copy' && (
          <Card
            title={`完善${platform.name}标题、正文与合规体检`}
            actions={
              <Button size="sm" kind="ghost" busy={complianceBusy} onClick={() => void handleCheckCompliance()}>
                🛡 执行合规体检
              </Button>
            }
          >
            <Stack gap={10}>
              <Field label={`作品标题（${title.length} / ${rule.title_max_len} 字）`}>
                <Input
                  value={title}
                  onChange={(v) => setTitle(v.slice(0, rule.title_max_len))}
                  placeholder={`输入${platform.name}作品标题...`}
                />
              </Field>
              <Field label={`作品简介 / 正文（${content.length} / ${rule.content_max_len} 字）`}>
                <Textarea
                  rows={5}
                  value={content}
                  onChange={(v) => setContent(v.slice(0, rule.content_max_len))}
                  placeholder="输入作品简介、分P说明或互动引导..."
                />
              </Field>
              <Field label={`标签（Enter 添加，${tags.length}/${rule.max_tags}）`}>
                <Stack gap={6}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input
                      className="input"
                      style={{ flex: 1 }}
                      value={tagInput}
                      placeholder="输入话题标签后回车"
                      onChange={(e) => setTagInput(e.target.value)}
                      onKeyDown={handleTagKeyDown}
                    />
                    <Button size="sm" onClick={addTag} disabled={!tagInput.trim()}>+ 添加</Button>
                  </div>
                  {tags.length > 0 && (
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      {tags.map((tg) => (
                        <Badge key={tg} tone="info">
                          #{tg}{' '}
                          <button
                            type="button"
                            onClick={() => setTags((p) => p.filter((x) => x !== tg))}
                            style={{ border: 'none', background: 'none', color: 'inherit', cursor: 'pointer', padding: 0 }}
                          >
                            ×
                          </button>
                        </Badge>
                      ))}
                    </div>
                  )}
                </Stack>
              </Field>
            </Stack>
          </Card>
        )}

        {/* 第 4 步：配置选项并导出/发布 */}
        {flowStep === 'publish' && (
          <Card
            title={`配置${platform.name}发布选项`}
            subtitle={`所有 4 步前置门禁已全部满足；可导出标准发布包 JSON，或安装「${platform.name}直连发布插件」后一键直发`}
          >
            <Stack gap={10}>
              <div style={{ display: 'grid', gridTemplateColumns: 'minmax(180px, 1fr) minmax(200px, 1fr)', gap: 10 }}>
                <Field label="可见范围">
                  <Select
                    value={visibility}
                    onChange={setVisibility}
                    options={rule.visibility_options.map((v) => ({ value: v, label: v }))}
                  />
                </Field>
                <Field label={`⏰ 定时发布（${rule.schedule_hint}）`}>
                  <div className="hstack" style={{ gap: 8 }}>
                    <input type="checkbox" checked={scheduleEnabled} onChange={(e) => setScheduleEnabled(e.target.checked)} />
                    <input
                      type="datetime-local"
                      className="input"
                      style={{ flex: 1 }}
                      disabled={!scheduleEnabled}
                      value={scheduleAt}
                      onChange={(e) => setScheduleAt(e.target.value)}
                    />
                  </div>
                </Field>
              </div>
              <div
                style={{
                  padding: '9px 12px',
                  borderRadius: 9,
                  background: 'var(--bg2)',
                  border: '1px solid var(--line)',
                  fontSize: 12.5,
                  color: 'var(--fg2)',
                }}
              >
                💡 当前平台「{platform.name}」与抖音、小红书完全遵循同一套 4 步前置门禁（账号 → 素材 → 文案合规 → 选项与校验）。点击右下角即可通过服务端全检并导出标准发布包 JSON（或前往插件市场接入直连投递器）。
              </div>
            </Stack>
          </Card>
        )}
      </PublishFlowShell>

      <MediaAssetPickerModal
        open={pickerOpen}
        acceptKind={publishType === 'video' ? 'video' : 'image'}
        multiple={publishType !== 'video'}
        maxSelect={publishType === 'video' ? 1 : rule.max_images}
        sourcePlatform={platform.platform_id}
        onClose={() => setPickerOpen(false)}
        onSelect={(picked) => {
          if (publishType === 'video') setSelectedMedia(picked.slice(0, 1))
          else setSelectedMedia((prev) => [...prev, ...picked].slice(0, rule.max_images))
        }}
      />

      <MediaAssetPickerModal
        open={coverPickerOpen}
        acceptKind="image"
        multiple={false}
        maxSelect={1}
        title={`🖼 选取${platform.name}视频封面`}
        sourcePlatform={platform.platform_id}
        onClose={() => setCoverPickerOpen(false)}
        onSelect={(picked) => {
          if (picked[0]) setCoverAsset(picked[0])
        }}
      />
    </Stack>
  )
}
