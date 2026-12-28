// 通用多平台 4 步发布标准流程组件（用于 B站 / 快手 / 视频号及任意新增扩展平台）。
//
// 严格沿用与抖音、小红书完全一致的 4 步前置门禁（账号与形态 → 媒体素材 → 文案与合规 → 配置与发布），
// 支持调用 Muse 一键生成图文/视频、从全平台统一素材库选用素材、服务端前置全检与标准发布包导出。

import { useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import { t, useLang } from '../i18n'
import { platformDisplayName } from '../PlatformContext'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { consumePublishHandoff, PUBLISH_HANDOFF_EVENT } from '../lib/handoffStore'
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
import { HelpTipPopover } from './HelpTip'
import { PublishFlowShell, type PublishFlowStepId } from './PublishFlowWizard'
import PublishPreflightCard from './PublishPreflightCard'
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

const VIS_PUBLIC = '\u516c\u5f00\u53ef\u89c1'
const VIS_FRIENDS = '\u4ec5\u4e92\u5173\u597d\u53cb\u53ef\u89c1'
const VIS_PRIVATE = '\u4ec5\u81ea\u5df1\u53ef\u89c1'
function getDefaultStyles() {
  return [
    { value: t('pubHub.gen.style.viral'), label: t('pubHub.gen.style.viral') },
    { value: t('pubHub.gen.style.review'), label: t('pubHub.gen.style.review') },
    { value: t('pubHub.gen.style.daily'), label: t('pubHub.gen.style.daily') },
    { value: t('pubHub.gen.style.edu'), label: t('pubHub.gen.style.edu') },
  ]
}
function visLabel(v: string): string {
  if (v === VIS_PUBLIC) return t('pubHub.vis.publicText')
  if (v === VIS_FRIENDS) return t('pubHub.vis.friendsText')
  if (v === VIS_PRIVATE) return t('pubHub.vis.privateText')
  return v
}

export default function GenericPlatformPublishFlow(props: {
  platform: PlatformSpec
  accounts: Account[]
  activeAccount: Account | null
  accountsLoading?: boolean
  onSelectAccount: (id: string) => void
}) {
  const [lang] = useLang()
  const { platform, accounts, activeAccount, accountsLoading = false, onSelectAccount } = props
  const platformName = platformDisplayName(platform, lang)
  const navigate = useNavigate()
  const { user } = useAuth()
  const draftKey = `generic.publish.${platform.platform_id}`
  const initialDraft = useMemo(
    () =>
      readSessionDraft<{
        flowStep?: PublishFlowStepId
        publishType?: 'video' | 'image_text'
        selectedMedia?: MediaAssetItem[]
        coverAsset?: MediaAssetItem | null
        title?: string
        content?: string
        tags?: string[]
        visibility?: string
        scheduleEnabled?: boolean
        scheduleAt?: string
      }>(user?.id, draftKey, {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )

  const [flowStep, setFlowStep] = useState<PublishFlowStepId>(initialDraft.flowStep || 'account')
  const [publishType, setPublishType] = useState<'video' | 'image_text'>(initialDraft.publishType || 'video')
  const [rule, setRule] = useState<PlatformRule>({
    platform_id: platform.platform_id,
    name: platform.name,
    publish_types: ['video', 'image_text'],
    title_max_len: platform.platform_id === 'bilibili' ? 80 : 50,
    content_max_len: 1500,
    max_images: 9,
    max_tags: 10,
    visibility_options: [VIS_PUBLIC, VIS_PRIVATE],
    schedule_hint: t('pubHub.gen.schedHint'),
    supports_direct_submit: false,
  })

  const [selectedMedia, setSelectedMedia] = useState<MediaAssetItem[]>(
    Array.isArray(initialDraft.selectedMedia) ? initialDraft.selectedMedia : [],
  )
  const [coverAsset, setCoverAsset] = useState<MediaAssetItem | null>(initialDraft.coverAsset ?? null)
  const [museVideoRendering, setMuseVideoRendering] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [coverPickerOpen, setCoverPickerOpen] = useState(false)
  const { enqueueUploads, activeCount: bgUploadCount, setTrayOpen, setTrayMinimized } = useMediaUpload()

  const [title, setTitle] = useState(initialDraft.title ?? '')
  const [content, setContent] = useState(initialDraft.content ?? '')
  const [tags, setTags] = useState<string[]>(Array.isArray(initialDraft.tags) ? initialDraft.tags : [])
  const [tagInput, setTagInput] = useState('')
  const [complianceScore, setComplianceScore] = useState<number | null>(null)
  const [complianceLevel, setComplianceLevel] = useState<string>('safe')
  const [complianceBusy, setComplianceBusy] = useState(false)

  const [visibility, setVisibility] = useState(initialDraft.visibility || VIS_PUBLIC)
  const [scheduleEnabled, setScheduleEnabled] = useState(Boolean(initialDraft.scheduleEnabled))
  const [scheduleAt, setScheduleAt] = useState(initialDraft.scheduleAt ?? '')
  const [preflightBusy, setPreflightBusy] = useState(false)

  // 自动持久化当前平台编辑草稿（按租户 userId + platform_id 隔离，切换 Tab / 平台或刷新不丢失）
  useEffect(() => {
    writeSessionDraft(user?.id, draftKey, {
      flowStep,
      publishType,
      selectedMedia,
      coverAsset,
      title,
      content,
      tags,
      visibility,
      scheduleEnabled,
      scheduleAt,
    })
  }, [
    user?.id,
    draftKey,
    flowStep,
    publishType,
    selectedMedia,
    coverAsset,
    title,
    content,
    tags,
    visibility,
    scheduleEnabled,
    scheduleAt,
  ])

  const fileInputRef = useRef<HTMLInputElement | null>(null)

  // 接收来自「AI 自动剪辑工坊」或其他模块的当前平台一键投递交接包
  useEffect(() => {
    let cancelled = false
    const applyHandoff = () => {
      const h = consumePublishHandoff(user?.id, platform.platform_id)
      if (!h) return
      if (h.title) setTitle(h.title.slice(0, rule.title_max_len))
      if (h.desc) setContent(h.desc.slice(0, rule.content_max_len))
      if (Array.isArray(h.tags) && h.tags.length > 0) {
        setTags((prev) => Array.from(new Set([...prev, ...h.tags!])).slice(0, rule.max_tags))
      }

      const rawIds = Array.isArray(h.mediaAssetIds)
        ? h.mediaAssetIds.map((x) => String(x || '').trim()).filter(Boolean)
        : []
      const coverId = String(h.coverAssetId || '').trim()

      if (rawIds.length === 0 && !coverId) {
        toast.success(t('pubHub.gen.handoffCopy', { source: h.sourceLabel, platform: platformName }))
        return
      }

      const expectedKind: 'video' | 'image' = h.mediaType === 'images' ? 'image' : 'video'
      if (h.mediaType === 'video') setPublishType('video')
      else if (h.mediaType === 'images') setPublishType('image_text')

      const makeFallback = (id: string, kind: 'video' | 'image'): MediaAssetItem => ({
        id,
        kind,
        title: h.title || id,
        tags: [],
        source: h.source || 'auto_edit',
        source_platform: platform.platform_id,
        mime: kind === 'video' ? 'video/mp4' : 'image/jpeg',
        size_bytes: 0,
        url: `/api/media_assets/${encodeURIComponent(id)}/file`,
        created_at: Math.floor(Date.now() / 1000),
      })

      const applyResolved = (resolved: MediaAssetItem[], cover: MediaAssetItem | null) => {
        const isVideo =
          h.mediaType === 'video' ||
          (h.mediaType !== 'images' && resolved.some((m) => m.kind === 'video'))
        if (isVideo) {
          setPublishType('video')
          if (resolved.length > 0) setSelectedMedia(resolved.slice(0, 1))
          if (cover) setCoverAsset(cover)
        } else if (resolved.length > 0) {
          setPublishType('image_text')
          setSelectedMedia(resolved.slice(0, rule.max_images))
        }
        toast.success(t('pubHub.gen.handoffMedia', { source: h.sourceLabel, platform: platformName, mediaKind: isVideo ? t('pubHub.gen.mediaVideo') : t('pubHub.gen.mediaImageText') }))
      }

      void api
        .get<{ ok?: boolean; items?: MediaAssetItem[] }>('/api/media_assets', { limit: 200 })
        .then((res) => {
          if (cancelled) return
          const byId = new Map((Array.isArray(res?.items) ? res.items : []).map((it) => [it.id, it]))
          const resolved = rawIds.map((id) => byId.get(id) ?? makeFallback(id, expectedKind))
          const cover = coverId ? byId.get(coverId) ?? makeFallback(coverId, 'image') : null
          applyResolved(resolved, cover)
        })
        .catch(() => {
          if (cancelled) return
          const fallbackList = rawIds.map((id) => makeFallback(id, expectedKind))
          const cover = coverId ? makeFallback(coverId, 'image') : null
          applyResolved(fallbackList, cover)
        })
    }
    applyHandoff()
    window.addEventListener(PUBLISH_HANDOFF_EVENT, applyHandoff)
    return () => {
      cancelled = true
      window.removeEventListener(PUBLISH_HANDOFF_EVENT, applyHandoff)
    }
  }, [user?.id, platform.platform_id, platformName, rule.title_max_len, rule.content_max_len, rule.max_tags, rule.max_images])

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
    if (!scheduleAt || Number.isNaN(ts)) return { ok: false, msg: t('pubHub.gen.schedInvalid') }
    const diff = ts - Date.now()
    if (diff < 2 * 3600 * 1000) return { ok: false, msg: t('pubHub.gen.schedTooSoon') }
    if (diff > 14 * 86400 * 1000) return { ok: false, msg: t('pubHub.gen.schedTooFar') }
    return { ok: true, msg: '' }
  }, [scheduleEnabled, scheduleAt, lang])

  const gate = useMemo(
    () => ({
      platformName: platformName,
      publishTypeLabel: publishType === 'video' ? t('pubHub.gen.typeVideo') : t('pubHub.gen.typeImageText'),
      accountReady,
      accountBadge: activeAccount?.label || activeAccount?.account_id || t('pubHub.wiz.ready'),
      accountMissingReason: t('pubHub.gen.bindAccount', { platform: platformName }),
      mediaReady,
      mediaBadge:
        selectedMedia[0]?.kind === 'video'
          ? t('pubHub.gen.videoReady', { cover: coverAsset ? t('pubHub.gen.plusCover') : '' })
          : selectedMedia.length > 0
            ? t('pubHub.gen.imgCount', { n: selectedMedia.length })
            : undefined,
      mediaMissingReason: museVideoRendering
        ? t('pubHub.gen.museRendering')
        : publishType === 'video'
          ? t('pubHub.gen.needVideo')
          : t('pubHub.gen.needImage'),
      copyReady,
      copyBadge: complianceScore !== null ? t('pubHub.gen.complianceScore', { score: complianceScore }) : t('pubHub.cover.charsBadge', { n: title.length || content.length }),
      copyMissingReason: !copyHasText
        ? t('pubHub.gen.needCopy')
        : title.length > rule.title_max_len
          ? t('pubHub.gen.titleTooLong', { max: rule.title_max_len })
          : t('pubHub.gen.needSafeFix'),
      scheduleReady: scheduleCheck.ok,
      scheduleMissingReason: scheduleCheck.msg,
    }),
    [
      platformName,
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
      lang,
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
      toast.warn(t('pubHub.gen.maxTags', { platform: platformName, max: rule.max_tags }))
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
      if (lv === 'safe') toast.success(t('pubHub.gen.compPerfect', { score: sc }))
      else toast.warn(t('pubHub.gen.compWarn', { score: sc }))
    } catch (e) {
      toast.warn(e instanceof Error ? e.message : t('pubHub.gen.compFailed'))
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
        toast.warn(blk?.issues?.[0] || t('pubHub.gen.preflightFail'))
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
      toast.success(t('pubHub.gen.exportSuccess', { platform: platformName }))
    } catch (e) {
      toast.warn(e instanceof Error ? e.message : t('pubHub.gen.verifyFailed'))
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
        accountsLoading={accountsLoading}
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
            {t('pubHub.gen.exportBtn', { platform: platformName })}
          </Button>
        }
      >
        {/* 第 1 步：账号与发布形态 */}
        {flowStep === 'account' && (
          <Stack gap={12}>
            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{t('pubHub.gen.step1AccountTitle', { platform: platformName })}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('pubHub.gen.acctHelpTitle')}
                    content={t('pubHub.gen.acctHelpContent')}
                  />
                </span>
              }
              actions={
                accounts.length === 0 ? (
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => navigate(`/user/accounts/${encodeURIComponent(platform.platform_id)}`)}
                  >
                    {t('pubHub.gen.goBindBtn', { platform: platformName })}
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
                        label: `${a.label || a.account_id}${a.is_default ? t('pubHub.gen.defaultTag') : ''}`,
                      }))}
                    />
                  </div>
                  <Badge tone="ok">{t('pubHub.gen.acctReadyBadge')}</Badge>
                </div>
              ) : (
                <Empty
                  label={t('pubHub.gen.noAccountTitle', { platform: platformName })}
                  hint={t('pubHub.gen.noAccountHint', { platform: platformName })}
                />
              )}
            </Card>

            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{t('pubHub.gen.step1FormatTitle')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('pubHub.gen.formatHelpTitle')}
                    content={t('pubHub.gen.formatHelpContent', { max: rule.max_images })}
                  />
                </span>
              }
            >
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
                {(
                  [
                    { k: 'video' as const, icon: '🎬', t: t('pubHub.gen.fmtVideo'), d: t('pubHub.gen.fmtVideoDesc') },
                    { k: 'image_text' as const, icon: '🖼', t: t('pubHub.gen.fmtImage'), d: t('pubHub.gen.fmtImageDesc', { max: rule.max_images }) },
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
                        {active && <Badge tone="info">{t('pubHub.gen.current')}</Badge>}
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
            platform={platform.platform_id}
            platformName={platformName}
            defaultMode={publishType === 'image_text' ? 'image_text' : 'video'}
            styleOptions={getDefaultStyles()}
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
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>
                    {publishType === 'video' ? t('pubHub.gen.videoMediaTitle', { n: selectedMedia.length }) : t('pubHub.gen.imageMediaTitle', { n: selectedMedia.length, max: rule.max_images })}
                  </span>
                  <HelpTipPopover
                    size="sm"
                    title={t('pubHub.gen.libHelpTitle')}
                    content={t('pubHub.gen.libHelpContent')}
                  />
                </span>
              }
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
                    {t('pubHub.gen.pickFromLib')}
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => fileInputRef.current?.click()}>
                    {t('pubHub.gen.uploadLocalAsync')}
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
                      {t('pubHub.gen.bgUploading', { n: bgUploadCount })}
                    </Button>
                  )}
                </div>
              }
            >
              <Stack gap={10}>
                {selectedMedia.length === 0 ? (
                  <Empty label={t('pubHub.gen.noMediaLabel')} hint={t('pubHub.gen.noMediaHint')} />
                ) : selectedMedia[0].kind === 'video' ? (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <MediaAuthPreview
                      kind="video"
                      src={selectedMedia[0].url}
                      signedUrl={selectedMedia[0].signed_url}
                      posterUrl={selectedMedia[0].poster_url}
                      controls
                      style={{ width: '100%', maxHeight: 320, objectFit: 'contain', background: '#000', borderRadius: 10, display: 'block' }}
                    />
                    <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                      <div className="hstack" style={{ gap: 6 }}>
                        <strong>{selectedMedia[0].title || selectedMedia[0].id}</strong>
                        <Badge tone="info">{fmtBytes(selectedMedia[0].size_bytes)}</Badge>
                      </div>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Button size="sm" kind="ghost" onClick={() => setCoverPickerOpen(true)}>
                          🖼 {coverAsset ? t('pubHub.gen.coverLabel', { title: coverAsset.title.slice(0, 12) }) : t('pubHub.gen.pickVideoCover')}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => setSelectedMedia([])}>{t('pubHub.gen.remove')}</Button>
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
                          signedUrl={m.signed_url}
                          alt={m.title}
                          style={{ width: '100%', aspectRatio: '3 / 4', objectFit: 'cover', display: 'block' }}
                        />
                        <div style={{ padding: 4, textAlign: 'center' }}>
                          <Button size="sm" kind="ghost" onClick={() => setSelectedMedia((p) => p.filter((_, i) => i !== idx))}>
                            {t('pubHub.gen.remove')}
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
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('pubHub.gen.step3CardTitle', { platform: platformName })}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('pubHub.gen.copyHelpTitle')}
                  content={t('pubHub.gen.copyHelpContent', { titleMax: rule.title_max_len, contentMax: rule.content_max_len, tagMax: rule.max_tags })}
                />
              </span>
            }
            actions={
              <Button size="sm" kind="ghost" busy={complianceBusy} onClick={() => void handleCheckCompliance()}>
                {t('pubHub.gen.runCompliance')}
              </Button>
            }
          >
            <Stack gap={10}>
              <Field label={t('pubHub.gen.titleLabel', { n: title.length, max: rule.title_max_len })}>
                <Input
                  value={title}
                  onChange={(v) => setTitle(v.slice(0, rule.title_max_len))}
                  placeholder={t('pubHub.gen.titlePh', { platform: platformName })}
                />
              </Field>
              <Field label={t('pubHub.gen.contentLabel', { n: content.length, max: rule.content_max_len })}>
                <Textarea
                  rows={5}
                  value={content}
                  onChange={(v) => setContent(v.slice(0, rule.content_max_len))}
                  placeholder={t('pubHub.gen.contentPh')}
                />
              </Field>
              <Field label={t('pubHub.gen.tagsLabel', { n: tags.length, max: rule.max_tags })}>
                <Stack gap={6}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input
                      className="input"
                      style={{ flex: 1 }}
                      value={tagInput}
                      placeholder={t('pubHub.gen.tagsPh')}
                      onChange={(e) => setTagInput(e.target.value)}
                      onKeyDown={handleTagKeyDown}
                    />
                    <Button size="sm" onClick={addTag} disabled={!tagInput.trim()}>{t('pubHub.gen.addBtn')}</Button>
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
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('pubHub.gen.step4CardTitle', { platform: platformName })}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('pubHub.gen.pubHelpTitle')}
                  items={[
                    t('pubHub.gen.pubHelp1', { platform: platformName }),
                    t('pubHub.gen.pubHelp2', { platform: platformName }),
                  ]}
                />
              </span>
            }
          >
            <Stack gap={10}>
              <PublishPreflightCard
                platform={platform.platform_id}
                publishType={publishType}
                accountId={activeAccount?.account_id || ''}
                mediaRefs={selectedMedia.map((m) => m.id)}
                coverRef={coverAsset?.id || ''}
                title={title}
                content={content}
                tags={tags}
                visibility={visibility}
                scheduleAt={scheduleEnabled ? scheduleAt : ''}
              />
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: 10 }}>
                <Field label={t('pubHub.gen.visibilityLabel')}>
                  <Select
                    value={visibility}
                    onChange={setVisibility}
                    options={rule.visibility_options.map((v) => ({ value: v, label: visLabel(v) }))}
                  />
                </Field>
                <Field label={t('pubHub.gen.scheduleLabel', { hint: rule.schedule_hint })}>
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
        title={t('pubHub.gen.pickCoverTitle', { platform: platformName })}
        sourcePlatform={platform.platform_id}
        onClose={() => setCoverPickerOpen(false)}
        onSelect={(picked) => {
          if (picked[0]) setCoverAsset(picked[0])
        }}
      />
    </Stack>
  )
}
