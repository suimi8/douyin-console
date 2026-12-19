import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useAction } from '../api'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
import { StepWizardBar, StepWizardFooter, type WizardStepDef } from './StepWizard'
import { toast } from './Toast'
import { t, useLang } from '../i18n'
import {
  Badge,
  Button,
  Card,
  Confirm,
  Empty,
  ErrorBox,
  Field,
  Input,
  Row,
  Stack,
  Textarea,
} from './ui'

type OtherFlowStep = 'collect' | 'compose' | 'publish'
type OtherReplyMode = 'ai_topic' | 'template_batch'

interface RecognizedVideo {
  ok?: boolean
  cached?: boolean
  aweme_id?: string
  kind?: string
  title?: string
  author?: string
  tags?: string[]
  music?: string
  cover?: string
  visual_summary?: string
  hot_comments?: string[]
  signals?: string[]
  recognized_summary?: string
  error?: string
}

interface SearchVideoRow {
  aweme_id: string
  kind?: string
  title?: string
  author?: string
  tags?: string[]
  duration_s?: number
  digg_count?: number
  comment_count?: number
  cover?: string
}

interface TargetVideoEntry {
  aweme_id: string
  raw_ref: string
  title: string
  author: string
  cover: string
  recognized_summary: string
  visual_summary: string
  hot_comments: string[]
  signals: string[]
  recognizing?: boolean
  recognize_error?: string
  comment_text: string
  comment_model: string
  comment_error: string
  selected: boolean
}

interface PublishResultRow {
  aweme_id: string
  title?: string
  author?: string
  comment_text?: string
  ok?: boolean
  status?: string
  cid?: string
  transport?: string
  error?: string
}

export default function OtherVideoCommentFlow(props: {
  accountId: string
  llmReady: boolean
  realSendReady: boolean
  sessionDegraded?: boolean
  protocolCommentReady?: boolean
  protocolCommentReason?: string
  canEnableRealSend?: boolean
  enablingRealSend?: boolean
  enableRealSendError?: unknown
  onEnableRealSend?: () => void
  onSwitchToOwn?: () => void
}) {
  const {
    llmReady,
    realSendReady,
    sessionDegraded = false,
    protocolCommentReady = true,
    protocolCommentReason = '',
    canEnableRealSend = true,
    enablingRealSend = false,
    enableRealSendError,
    onEnableRealSend,
  } = props
  useLang()
  const { showDetails } = useViewMode()

  const [step, setStep] = useState<OtherFlowStep>('collect')
  const [sourceTab, setSourceTab] = useState<'paste' | 'search'>('paste')

  // Step 1: 添加与识别他人视频
  const [pasteInput, setPasteInput] = useState('')
  const [searchKw, setSearchKw] = useState('')
  const [searchResults, setSearchResults] = useState<SearchVideoRow[]>([])
  const [videos, setVideos] = useState<TargetVideoEntry[]>([])
  const [recognizingIds, setRecognizingIds] = useState<Record<string, boolean>>({})

  // Step 2: 提示词/话术与评论预览
  const [replyMode, setReplyMode] = useState<OtherReplyMode>('ai_topic')
  const [topicPrompt, setTopicPrompt] = useState('')
  const [extraStyle, setExtraStyle] = useState('')
  const [templatesText, setTemplatesText] = useState(
    () => t('opsEx.other.defaultTemplates'),
  )
  const [regeneratingId, setRegeneratingId] = useState('')

  // Step 3: 批量发送与结果
  const [minInterval, setMinInterval] = useState('4')
  const [maxInterval, setMaxInterval] = useState('8')
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [publishSummary, setPublishSummary] = useState<{
    sent: number
    failed: number
    skipped: number
    results: PublishResultRow[]
  } | null>(null)

  const addAndRecognizeAction = useAction(async () => {
    const lines = pasteInput
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean)
    if (lines.length === 0) {
      throw new Error(t('opsEx.other.errNoUrl'))
    }
    const addedEntries: TargetVideoEntry[] = []
    const errors: string[] = []
    for (const raw of lines.slice(0, 12)) {
      try {
        const rec = await api.post<RecognizedVideo>(
          '/api/comment_ai/recognize_video',
          { target: raw, with_vision: true },
          undefined,
          45000,
        )
        if (!rec.ok || !rec.aweme_id) {
          errors.push(`${raw.slice(0, 32)}: ${rec.error || t('opsEx.other.errNoId')}`)
          continue
        }
        addedEntries.push({
          aweme_id: rec.aweme_id,
          raw_ref: raw,
          title: rec.title || '',
          author: rec.author || '',
          cover: rec.cover || '',
          recognized_summary: rec.recognized_summary || '',
          visual_summary: rec.visual_summary || '',
          hot_comments: rec.hot_comments || [],
          signals: rec.signals || [],
          comment_text: '',
          comment_model: '',
          comment_error: '',
          selected: true,
        })
      } catch (e: unknown) {
        errors.push(`${raw.slice(0, 32)}: ${e instanceof Error ? e.message : t('opsEx.other.errRecFail')}`)
      }
    }
    if (addedEntries.length > 0) {
      setVideos((prev) => {
        const map = new Map(prev.map((v) => [v.aweme_id, v]))
        for (const item of addedEntries) {
          const old = map.get(item.aweme_id)
          map.set(item.aweme_id, old ? { ...old, ...item, comment_text: old.comment_text } : item)
        }
        return Array.from(map.values())
      })
      setPasteInput('')
      toast.success(t('opsEx.other.addedOk', { n: addedEntries.length }))
    }
    if (errors.length > 0) {
      if (addedEntries.length === 0) {
        throw new Error(errors.join('；'))
      }
      toast.warn(t('opsEx.other.partialWarn', { errs: errors.slice(0, 2).join('; ') }))
    }
    return { added: addedEntries.length, errors }
  })

  const searchAction = useAction(async () => {
    const kw = searchKw.trim()
    if (!kw) throw new Error(t('opsEx.other.errNoKw'))
    const res = await api.post<{ ok?: boolean; items?: SearchVideoRow[]; error?: string }>(
      '/api/comment_ai/other_videos/search',
      { keyword: kw, count: 12 },
      undefined,
      30000,
    )
    if (res.ok === false) throw new Error(res.error || t('opsEx.other.errSearchFail'))
    const rows = res.items || []
    setSearchResults(rows)
    if (rows.length === 0) toast.info(t('opsEx.other.searchEmpty'))
    return rows
  })

  const toggleSearchPick = (row: SearchVideoRow) => {
    setVideos((prev) => {
      if (prev.some((v) => v.aweme_id === row.aweme_id)) {
        return prev.filter((v) => v.aweme_id !== row.aweme_id)
      }
      return [
        ...prev,
        {
          aweme_id: row.aweme_id,
          raw_ref: row.aweme_id,
          title: row.title || '',
          author: row.author || '',
          cover: row.cover || '',
          recognized_summary: '',
          visual_summary: '',
          hot_comments: [],
          signals: row.title ? [t('opsEx.other.sigTitleTag')] : [],
          comment_text: '',
          comment_model: '',
          comment_error: '',
          selected: true,
        },
      ]
    })
  }

  const recognizeOne = async (awemeId: string, force = true) => {
    setRecognizingIds((prev) => ({ ...prev, [awemeId]: true }))
    try {
      const rec = await api.post<RecognizedVideo>(
        '/api/comment_ai/recognize_video',
        { target: awemeId, with_vision: true, force_refresh: force },
        undefined,
        45000,
      )
      if (!rec.ok) throw new Error(rec.error || t('opsEx.other.errRecFail'))
      setVideos((prev) =>
        prev.map((v) =>
          v.aweme_id === awemeId
            ? {
                ...v,
                title: rec.title || v.title,
                author: rec.author || v.author,
                cover: rec.cover || v.cover,
                recognized_summary: rec.recognized_summary || v.recognized_summary,
                visual_summary: rec.visual_summary || '',
                hot_comments: rec.hot_comments || [],
                signals: rec.signals || [],
                recognize_error: '',
              }
            : v,
        ),
      )
      toast.success(t('opsEx.other.recDone'))
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : t('opsEx.other.errRecFail')
      setVideos((prev) =>
        prev.map((v) => (v.aweme_id === awemeId ? { ...v, recognize_error: msg } : v)),
      )
      toast.error(msg)
    } finally {
      setRecognizingIds((prev) => ({ ...prev, [awemeId]: false }))
    }
  }

  const previewBatchAction = useAction(async () => {
    if (videos.length === 0) throw new Error(t('opsEx.other.errNeedVideo'))
    if (replyMode === 'ai_topic' && !topicPrompt.trim()) {
      throw new Error(t('opsEx.other.errNeedTopic'))
    }
    const tpls = templatesText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean)
    if (replyMode === 'template_batch' && tpls.length === 0) {
      throw new Error(t('opsEx.other.errNeedTpl'))
    }
    const res = await api.post<{
      ok?: boolean
      error?: string
      ready_count?: number
      items?: Array<{
        aweme_id: string
        title?: string
        author?: string
        cover?: string
        recognized_video?: RecognizedVideo | null
        recognized_summary?: string
        ok?: boolean
        comment_text?: string
        model?: string
        error?: string
      }>
    }>(
      '/api/comment_ai/other_videos/preview_batch',
      {
        videos: videos.map((v) => ({
          aweme_id: v.aweme_id,
          video_url: v.raw_ref,
          title: v.title,
          author: v.author,
          cover: v.cover,
          recognized_summary: v.recognized_summary,
        })),
        reply_mode: replyMode,
        topic_prompt: topicPrompt.trim(),
        templates: tpls,
        prompt_override: extraStyle.trim(),
        auto_recognize: true,
        with_vision: true,
      },
      undefined,
      120000,
    )
    if (res.ok === false && (!res.items || res.items.length === 0)) {
      throw new Error(res.error || t('opsEx.other.errGenPrev'))
    }
    const resMap = new Map((res.items || []).map((it) => [it.aweme_id, it]))
    setVideos((prev) =>
      prev.map((v) => {
        const hit = resMap.get(v.aweme_id)
        if (!hit) return v
        const rv = hit.recognized_video
        return {
          ...v,
          title: hit.title || rv?.title || v.title,
          author: hit.author || rv?.author || v.author,
          cover: hit.cover || rv?.cover || v.cover,
          recognized_summary: hit.recognized_summary || rv?.recognized_summary || v.recognized_summary,
          visual_summary: rv?.visual_summary || v.visual_summary,
          hot_comments: rv?.hot_comments || v.hot_comments,
          signals: rv?.signals || v.signals,
          comment_text: hit.ok ? hit.comment_text || '' : v.comment_text,
          comment_model: hit.model || v.comment_model,
          comment_error: hit.ok ? '' : hit.error || t('opsEx.other.errGenOne'),
        }
      }),
    )
    toast.success(t('opsEx.other.genOk', { n: res.ready_count ?? 0 }))
    return res
  })

  const regenerateSingle = async (v: TargetVideoEntry) => {
    if (!topicPrompt.trim()) {
      toast.warn(t('opsEx.other.warnNeedTopic'))
      return
    }
    setRegeneratingId(v.aweme_id)
    try {
      const r = await api.post<{ ok?: boolean; reply?: string; model?: string; error?: string; recognized_video?: RecognizedVideo | null }>(
        '/api/comment_ai/preview',
        {
          mode: 'other_video',
          comment_text: topicPrompt.trim(),
          topic_prompt: topicPrompt.trim(),
          aweme_desc: v.recognized_summary || v.title || v.aweme_id,
          video_url: v.recognized_summary ? '' : v.raw_ref || v.aweme_id,
          auto_recognize: !v.recognized_summary,
          author: v.author || t('opsEx.other.defaultAuthor'),
          prompt_override: extraStyle.trim() || undefined,
        },
        undefined,
        45000,
      )
      if (!r.ok) throw new Error(r.error || t('opsEx.other.errRegen'))
      setVideos((prev) =>
        prev.map((it) =>
          it.aweme_id === v.aweme_id
            ? {
                ...it,
                comment_text: r.reply || it.comment_text,
                comment_model: r.model || it.comment_model,
                comment_error: '',
                recognized_summary: r.recognized_video?.recognized_summary || it.recognized_summary,
                visual_summary: r.recognized_video?.visual_summary || it.visual_summary,
                signals: r.recognized_video?.signals || it.signals,
              }
            : it,
        ),
      )
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : t('opsEx.other.errVariant'))
    } finally {
      setRegeneratingId('')
    }
  }

  const readyToSendItems = useMemo(
    () => videos.filter((v) => v.selected && v.comment_text.trim()),
    [videos],
  )

  const publishBatchAction = useAction(async () => {
    if (readyToSendItems.length === 0) {
      throw new Error(t('opsEx.other.errNoChecked'))
    }
    const res = await api.post<{
      ok?: boolean
      blocked?: boolean
      error?: string
      sent?: number
      failed?: number
      skipped?: number
      results?: PublishResultRow[]
    }>(
      '/api/comment_ai/other_videos/publish_batch',
      {
        items: readyToSendItems.map((v) => ({
          aweme_id: v.aweme_id,
          title: v.title,
          author: v.author,
          comment_text: v.comment_text.trim(),
        })),
        confirm: true,
        min_interval_s: Number(minInterval) || 4,
        max_interval_s: Number(maxInterval) || 8,
      },
      undefined,
      180000,
    )
    if (res.blocked) {
      throw new Error(res.error || t('opsEx.other.errGateOff'))
    }
    const summary = {
      sent: res.sent ?? 0,
      failed: res.failed ?? 0,
      skipped: res.skipped ?? 0,
      results: res.results || [],
    }
    setPublishSummary(summary)
    setConfirmOpen(false)
    if (summary.sent > 0) {
      toast.success(t('opsEx.other.pubOk', { sent: summary.sent, failed: summary.failed ? t('opsEx.other.pubOkFailPart', { n: summary.failed }) : '' }))
    } else if (summary.failed > 0) {
      const firstErr = summary.results.find((r) => !r.ok && r.error)?.error || ''
      toast.error(
        firstErr
          ? t('opsEx.other.pubFailWithErr', { n: summary.failed, err: firstErr })
          : t('opsEx.other.pubFailSee', { n: summary.failed }),
      )
    }
    return summary
  })

  const step1Done = videos.length > 0
  const step2Done = readyToSendItems.length > 0
  const step3Done = Boolean(publishSummary && publishSummary.sent > 0)

  const wizardSteps: WizardStepDef<OtherFlowStep>[] = [
    {
      id: 'collect',
      title: t('opsEx.other.s1Title'),
      desc: t('opsEx.other.s1Desc'),
      unlocked: true,
      done: step1Done,
      badge: t('opsEx.other.s1Badge', { n: videos.length }),
    },
    {
      id: 'compose',
      title: t('opsEx.other.s2Title'),
      desc: t('opsEx.other.s2Desc'),
      unlocked: step1Done,
      done: step2Done,
      badge: step2Done ? t('opsEx.other.s2BadgeReady', { n: readyToSendItems.length }) : t('opsEx.other.s2BadgeWait'),
      lockReason: t('opsEx.other.errNeedVideo'),
    },
    {
      id: 'publish',
      title: t('opsEx.other.s3Title'),
      desc: t('opsEx.other.s3Desc'),
      unlocked: step2Done,
      done: step3Done,
      badge: realSendReady ? t('opsEx.other.s3BadgeReady') : t('opsEx.other.s3BadgeNeed'),
      lockReason: t('opsEx.other.s3Lock'),
    },
  ]

  return (
    <Stack gap={14}>
      <StepWizardBar
        title={t('opsEx.other.wizTitle')}
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
      />

      {/* ==================================== 第 1 步：添加并自动识别他人视频 ==================================== */}
      {step === 'collect' && (
        <div className="wiz-panel-stage">
          <SimpleGuideBox
            step={1}
            title={t('opsEx.other.g1Title')}
            summary={t('opsEx.other.g1Summary')}
          />

          <Card
            title={t('opsEx.other.addCardTitle')}
            subtitle={t('opsEx.other.addCardSub')}
            actions={
              <Row gap={6}>
                <Button
                  size="sm"
                  kind={sourceTab === 'paste' ? 'primary' : 'ghost'}
                  onClick={() => setSourceTab('paste')}
                >
                  {t('opsEx.other.tabPaste')}
                </Button>
                <Button
                  size="sm"
                  kind={sourceTab === 'search' ? 'primary' : 'ghost'}
                  onClick={() => setSourceTab('search')}
                >
                  {t('opsEx.other.tabSearch')}
                </Button>
              </Row>
            }
          >
            {sourceTab === 'paste' ? (
              <Stack gap={10}>
                <Field
                  label={t('opsEx.other.pasteLbl')}
                  hint={t('opsEx.other.pasteHint')}
                >
                  <Textarea
                    rows={3}
                    value={pasteInput}
                    onChange={setPasteInput}
                    placeholder={t('opsEx.other.pastePh')}
                  />
                </Field>
                <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                  <Button
                    kind="primary"
                    busy={addAndRecognizeAction.busy}
                    disabled={!pasteInput.trim()}
                    onClick={() => void addAndRecognizeAction.run()}
                  >
                    {addAndRecognizeAction.busy ? t('opsEx.other.recBusy') : t('opsEx.other.addRecBtn')}
                  </Button>
                </div>
                {addAndRecognizeAction.error && <ErrorBox error={addAndRecognizeAction.error} />}
              </Stack>
            ) : (
              <Stack gap={12}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                  <div style={{ flex: '1 1 260px' }}>
                    <Field label={t('opsEx.other.searchLbl')}>
                      <Input
                        value={searchKw}
                        onChange={setSearchKw}
                        placeholder={t('opsEx.other.searchPh')}
                      />
                    </Field>
                  </div>
                  <Button
                    kind="primary"
                    busy={searchAction.busy}
                    disabled={!searchKw.trim()}
                    onClick={() => void searchAction.run()}
                  >
                    {searchAction.busy ? t('opsEx.other.searching') : t('opsEx.other.searchBtn')}
                  </Button>
                </div>
                {searchAction.error && <ErrorBox error={searchAction.error} />}
                {searchResults.length > 0 && (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 10 }}>
                    {searchResults.map((row) => {
                      const picked = videos.some((v) => v.aweme_id === row.aweme_id)
                      return (
                        <div
                          key={row.aweme_id}
                          style={{
                            display: 'flex',
                            gap: 10,
                            padding: 10,
                            borderRadius: 10,
                            border: picked ? '1.5px solid #2563eb' : '1px solid var(--line)',
                            background: picked ? 'rgba(37, 99, 235, 0.06)' : 'var(--bg)',
                            alignItems: 'flex-start',
                          }}
                        >
                          {row.cover && (
                            <img
                              src={row.cover}
                              alt=""
                              referrerPolicy="no-referrer"
                              style={{ width: 52, height: 68, objectFit: 'cover', borderRadius: 6, flexShrink: 0 }}
                            />
                          )}
                          <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 4 }}>
                            <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--fg)' }} className="clamp-2">
                              {row.title || t('opsEx.other.videoFallback', { id: row.aweme_id })}
                            </div>
                            <div className="hint" style={{ fontSize: 11.5 }}>
                              @{row.author || t('opsEx.other.unknownAuthor')} · 👍 {row.digg_count ?? 0} · 💬 {row.comment_count ?? 0}
                            </div>
                            <div style={{ marginTop: 2 }}>
                              <Button
                                size="sm"
                                kind={picked ? 'primary' : 'ghost'}
                                onClick={() => toggleSearchPick(row)}
                              >
                                {picked ? t('opsEx.other.pickedBtn') : t('opsEx.other.pickBtn')}
                              </Button>
                            </div>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                )}
              </Stack>
            )}
          </Card>

          {/* 已选他人视频清单 */}
          <Card
            title={t('opsEx.other.listTitle', { n: videos.length })}
            subtitle={t('opsEx.other.listSub')}
            actions={
              videos.length > 0 ? (
                <Button size="sm" kind="ghost" onClick={() => setVideos([])}>
                  {t('opsEx.other.clearList')}
                </Button>
              ) : undefined
            }
          >
            {videos.length === 0 ? (
              <Empty
                label={t('opsEx.other.emptyList')}
                hint={t('opsEx.other.emptyListHint')}
              />
            ) : (
              <Stack gap={10}>
                {videos.map((v) => (
                  <div
                    key={v.aweme_id}
                    style={{
                      display: 'flex',
                      gap: 12,
                      padding: '10px 12px',
                      borderRadius: 10,
                      border: '1px solid var(--line)',
                      background: 'var(--bg)',
                      alignItems: 'flex-start',
                    }}
                  >
                    {v.cover && (
                      <img
                        src={v.cover}
                        alt=""
                        referrerPolicy="no-referrer"
                        style={{ width: 56, height: 74, objectFit: 'cover', borderRadius: 6, flexShrink: 0 }}
                      />
                    )}
                    <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <strong style={{ fontSize: 13 }}>{v.author ? `@${v.author}` : t('opsEx.other.videoFallback', { id: v.aweme_id })}</strong>
                        {v.signals.map((s) => (
                          <Badge key={s} tone="ok">{s}</Badge>
                        ))}
                        {v.signals.length === 0 && <Badge tone="warn">{t('opsEx.other.unrecognizedBadge')}</Badge>}
                        {showDetails && <span className="hint" style={{ fontSize: 11 }}>ID: {v.aweme_id}</span>}
                      </div>
                      {v.visual_summary && (
                        <div style={{ fontSize: 12.5 }}>
                          <strong>{t('opsEx.other.lblVisual')}</strong>
                          {v.visual_summary}
                        </div>
                      )}
                      {v.title && (
                        <div className="hint" style={{ fontSize: 12 }}>
                          <strong>{t('opsEx.other.lblTitle')}</strong>
                          {v.title}
                        </div>
                      )}
                      {v.hot_comments.length > 0 && (
                        <div className="hint" style={{ fontSize: 11.5 }}>
                          <strong>{t('opsEx.other.lblHot')}</strong>
                          {v.hot_comments.join(' / ')}
                        </div>
                      )}
                      {v.recognize_error && (
                        <div style={{ fontSize: 12, color: '#ef4444' }}>{t('opsEx.other.recTipPrefix', { err: v.recognize_error })}</div>
                      )}
                    </div>
                    <Row gap={6}>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={Boolean(recognizingIds[v.aweme_id])}
                        onClick={() => void recognizeOne(v.aweme_id, true)}
                      >
                        {t('opsEx.other.btnVision')}
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => setVideos((prev) => prev.filter((x) => x.aweme_id !== v.aweme_id))}
                      >
                        {t('opsEx.other.btnRemove')}
                      </Button>
                    </Row>
                  </div>
                ))}
              </Stack>
            )}
          </Card>

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={t('opsEx.other.pend1')}
            readyHint={t('opsEx.other.ready1', { n: videos.length })}
          />
        </div>
      )}

      {/* ==================================== 第 2 步：提示词/话术与逐条预览 ==================================== */}
      {step === 'compose' && (
        <div className="wiz-panel-stage">
          <SimpleGuideBox
            step={2}
            title={t('opsEx.other.g2Title')}
            summary={t('opsEx.other.g2Summary')}
          />

          <Card
            title={t('opsEx.other.cfgTitle')}
            subtitle={t('opsEx.other.cfgSub')}
            actions={
              <Row gap={6}>
                <Button
                  size="sm"
                  kind={replyMode === 'ai_topic' ? 'primary' : 'ghost'}
                  onClick={() => setReplyMode('ai_topic')}
                >
                  {t('opsEx.other.modeAi')}
                </Button>
                <Button
                  size="sm"
                  kind={replyMode === 'template_batch' ? 'primary' : 'ghost'}
                  onClick={() => setReplyMode('template_batch')}
                >
                  {t('opsEx.other.modeTpl')}
                </Button>
              </Row>
            }
          >
            <Stack gap={12}>
              {replyMode === 'ai_topic' ? (
                <>
                  {!llmReady && (
                    <ErrorBox error={new Error(t('opsEx.other.llmErr'))} />
                  )}
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 10 }}>
                    <Field
                      label={t('opsEx.other.topicLbl')}
                      hint={t('opsEx.other.topicHint')}
                    >
                      <Input
                        value={topicPrompt}
                        onChange={setTopicPrompt}
                        placeholder={t('opsEx.other.topicPh')}
                      />
                    </Field>
                    <Field
                      label={t('opsEx.other.styleLbl')}
                      hint={t('opsEx.other.styleHint')}
                    >
                      <Input
                        value={extraStyle}
                        onChange={setExtraStyle}
                        placeholder={t('opsEx.other.stylePh')}
                      />
                    </Field>
                  </div>
                </>
              ) : (
                <>
                  <Field label={t('opsEx.other.tplTopicLbl')}>
                    <Input value={topicPrompt} onChange={setTopicPrompt} placeholder={t('opsEx.other.tplTopicPh')} />
                  </Field>
                  <Field
                    label={t('opsEx.other.tplLibLbl')}
                    hint={t('opsEx.other.tplLibHint')}
                  >
                    <Textarea rows={4} value={templatesText} onChange={setTemplatesText} />
                  </Field>
                </>
              )}

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <Button
                  kind="primary"
                  busy={previewBatchAction.busy}
                  disabled={videos.length === 0 || (replyMode === 'ai_topic' && !topicPrompt.trim())}
                  onClick={() => void previewBatchAction.run()}
                >
                  {previewBatchAction.busy
                    ? t('opsEx.other.genBusy')
                    : t('opsEx.other.genAllBtn', { n: videos.length })}
                </Button>
              </div>
              {previewBatchAction.error && <ErrorBox error={previewBatchAction.error} />}
            </Stack>
          </Card>

          {/* 逐条视频评论预览与微调 */}
          <Card
            title={t('opsEx.other.prevTitle', { ready: readyToSendItems.length, total: videos.length })}
            subtitle={t('opsEx.other.prevSub')}
          >
            <Stack gap={12}>
              {videos.map((v) => (
                <div
                  key={v.aweme_id}
                  style={{
                    padding: 12,
                    borderRadius: 10,
                    border: v.selected ? '1px solid rgba(37, 99, 235, 0.35)' : '1px solid var(--line)',
                    background: 'var(--bg)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
                    <input
                      type="checkbox"
                      checked={v.selected}
                      onChange={(e) =>
                        setVideos((prev) =>
                          prev.map((x) => (x.aweme_id === v.aweme_id ? { ...x, selected: e.target.checked } : x)),
                        )
                      }
                      style={{ marginTop: 4 }}
                    />
                    {v.cover && (
                      <img
                        src={v.cover}
                        alt=""
                        referrerPolicy="no-referrer"
                        style={{ width: 44, height: 58, objectFit: 'cover', borderRadius: 5, flexShrink: 0 }}
                      />
                    )}
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <strong style={{ fontSize: 13 }}>@{v.author || v.aweme_id}</strong>
                        {v.comment_model && <Badge tone="info">{v.comment_model}</Badge>}
                        {v.signals.slice(0, 3).map((s) => (
                          <Badge key={s} tone="ok">{s}</Badge>
                        ))}
                      </div>
                      <div className="hint" style={{ fontSize: 12, marginTop: 2 }}>
                        {v.visual_summary || v.title || t('opsEx.other.videoFallback', { id: v.aweme_id })}
                      </div>
                    </div>
                    {replyMode === 'ai_topic' && (
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={regeneratingId === v.aweme_id}
                        onClick={() => void regenerateSingle(v)}
                      >
                        {t('opsEx.other.variantBtn')}
                      </Button>
                    )}
                  </div>

                  <Textarea
                    rows={2}
                    value={v.comment_text}
                    onChange={(val) =>
                      setVideos((prev) =>
                        prev.map((x) =>
                          x.aweme_id === v.aweme_id ? { ...x, comment_text: val, comment_error: '' } : x,
                        ),
                      )
                    }
                    placeholder={t('opsEx.other.commentPh')}
                  />
                  {v.comment_error && <div style={{ fontSize: 12, color: '#ef4444' }}>⚠️ {v.comment_error}</div>}
                </div>
              ))}
            </Stack>
          </Card>

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={t('opsEx.other.pend2')}
            readyHint={t('opsEx.other.ready2', { n: readyToSendItems.length })}
          />
        </div>
      )}

      {/* ==================================== 第 3 步：安全批量发送 ==================================== */}
      {step === 'publish' && (
        <div className="wiz-panel-stage">
          <SimpleGuideBox
            step={3}
            title={t('opsEx.other.g3Title')}
            summary={t('opsEx.other.g3Summary')}
          />

          <Card
            title={t('opsEx.other.pubCardTitle')}
            subtitle={t('opsEx.other.pubCardSub', { n: readyToSendItems.length })}
          >
            <Stack gap={12}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 10,
                  padding: '10px 14px',
                  borderRadius: 8,
                  background: realSendReady ? 'rgba(16, 185, 129, 0.08)' : 'rgba(245, 158, 11, 0.1)',
                  border: realSendReady ? '1px solid rgba(16, 185, 129, 0.3)' : '1px solid rgba(245, 158, 11, 0.35)',
                  fontSize: 13,
                }}
              >
                <div>
                  {realSendReady ? (
                    <span>{t('opsEx.other.gateOnPre')}<strong>{t('opsEx.other.gateOnStrong')}</strong>{t('opsEx.other.gateOnPost')}</span>
                  ) : (
                    <span>{t('opsEx.other.gateOffPre')}<strong>{t('opsEx.other.gateOffStrong')}</strong>{t('opsEx.other.gateOffPost')}</span>
                  )}
                </div>
                {!realSendReady && canEnableRealSend && onEnableRealSend && (
                  <Button
                    size="sm"
                    kind="primary"
                    busy={enablingRealSend}
                    onClick={onEnableRealSend}
                  >
                    {enablingRealSend ? t('opsEx.other.enablingGate') : t('opsEx.other.enableGateBtn')}
                  </Button>
                )}
                {!realSendReady && !canEnableRealSend && (
                  <Badge tone="warn">{t('opsEx.other.needAdminGate')}</Badge>
                )}
              </div>
              {enableRealSendError ? <ErrorBox error={enableRealSendError} /> : null}

              {!protocolCommentReady && !sessionDegraded && (
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 10,
                    padding: '10px 14px',
                    borderRadius: 8,
                    background: 'rgba(245, 158, 11, 0.1)',
                    border: '1px solid rgba(245, 158, 11, 0.4)',
                    fontSize: 13,
                  }}
                >
                  <div style={{ flex: 1, minWidth: 240 }}>
                    <strong>{t('opsEx.other.ecWarnTitle')}</strong>
                    <div style={{ marginTop: 3, fontSize: 12.5, color: 'var(--fg2)' }}>
                      {protocolCommentReason || t('opsEx.other.ecWarnFallback')}
                    </div>
                  </div>
                  <Link className="btn btn-primary btn-sm" to="/user/accounts">
                    {t('opsEx.other.goQrBtn')}
                  </Link>
                </div>
              )}

              {sessionDegraded && (
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 10,
                    padding: '10px 14px',
                    borderRadius: 8,
                    background: 'rgba(239, 68, 68, 0.08)',
                    border: '1px solid rgba(239, 68, 68, 0.3)',
                    fontSize: 13,
                  }}
                >
                  <span>
                    {t('opsEx.other.degradedPre')}<strong>{t('opsEx.other.degradedStrong')}</strong>{t('opsEx.other.degradedPost')}
                  </span>
                  <Link className="btn btn-primary btn-sm" to="/user/accounts">
                    {t('opsEx.other.reloginBtn')}
                  </Link>
                </div>
              )}

              {showDetails && (
                <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                  <div style={{ width: 140 }}>
                    <Field label={t('opsEx.other.minIntLbl')}>
                      <Input type="number" value={minInterval} onChange={setMinInterval} />
                    </Field>
                  </div>
                  <div style={{ width: 140 }}>
                    <Field label={t('opsEx.other.maxIntLbl')}>
                      <Input type="number" value={maxInterval} onChange={setMaxInterval} />
                    </Field>
                  </div>
                </div>
              )}

              {/* 待发预览列表 */}
              <Stack gap={6}>
                {readyToSendItems.map((v, idx) => (
                  <div
                    key={v.aweme_id}
                    style={{
                      padding: '8px 12px',
                      borderRadius: 8,
                      border: '1px solid var(--line)',
                      fontSize: 12.5,
                    }}
                  >
                    <div>
                      <strong>{idx + 1}. @{v.author || v.aweme_id}</strong>
                      <span className="hint" style={{ marginLeft: 8 }}>{(v.title || v.visual_summary || '').slice(0, 48)}</span>
                    </div>
                    <div style={{ marginTop: 4, color: 'var(--fg)' }}>💬 {v.comment_text}</div>
                  </div>
                ))}
              </Stack>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <Button kind="ghost" onClick={() => setStep('compose')}>
                  {t('opsEx.other.backEdit')}
                </Button>
                <Button
                  kind="primary"
                  busy={publishBatchAction.busy}
                  disabled={!realSendReady || readyToSendItems.length === 0}
                  onClick={() => setConfirmOpen(true)}
                >
                  {publishBatchAction.busy
                    ? t('opsEx.other.sendingBusy')
                    : t('opsEx.other.sendBatchBtn', { n: readyToSendItems.length })}
                </Button>
              </div>
              {publishBatchAction.error && <ErrorBox error={publishBatchAction.error} />}
              {publishSummary && publishSummary.failed > 0 && (() => {
                const firstErr = publishSummary.results.find((r) => !r.ok && r.error)?.error || ''
                const needRelogin = /\u672a\u767b\u5f55|\u767b\u5f55\u6001\u5df2\u5931\u6548|Cookie|\u626b\u7801|\u8e22\u7ebf|403|\u79c1\u94a5|TicketGuard|\u9632\u6389\u7ebf/.test(firstErr)
                return (
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: 10,
                      padding: '10px 14px',
                      borderRadius: 8,
                      background: 'rgba(239, 68, 68, 0.08)',
                      border: '1px solid rgba(239, 68, 68, 0.35)',
                      fontSize: 12.5,
                    }}
                  >
                    <div style={{ flex: 1, minWidth: 220 }}>
                      <strong style={{ color: '#ef4444' }}>
                        {t('opsEx.other.failBanner', { n: publishSummary.failed })}
                      </strong>
                      {firstErr && <div style={{ marginTop: 3, color: 'var(--fg)' }}>{firstErr}</div>}
                    </div>
                    {needRelogin && (
                      <Link className="btn btn-primary btn-sm" to="/user/accounts">
                        {t('opsEx.other.reloginAccountBtn')}
                      </Link>
                    )}
                  </div>
                )
              })()}
            </Stack>
          </Card>

          {publishSummary && (
            <Card
              title={t('opsEx.other.resTitle', { sent: publishSummary.sent, failed: publishSummary.failed, skipped: publishSummary.skipped })}
            >
              <Stack gap={8}>
                {publishSummary.results.map((r, i) => (
                  <div
                    key={`${r.aweme_id}-${i}`}
                    style={{
                      padding: '8px 12px',
                      borderRadius: 8,
                      border: '1px solid var(--line)',
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: 10,
                      flexWrap: 'wrap',
                      fontSize: 12.5,
                    }}
                  >
                    <div style={{ flex: 1, minWidth: 200 }}>
                      <div>
                        <strong>@{r.author || r.aweme_id}</strong>：{r.comment_text}
                      </div>
                      {r.error && <div style={{ color: '#ef4444', marginTop: 2 }}>{r.error}</div>}
                    </div>
                    <Row gap={6}>
                      <Badge tone={r.ok ? 'ok' : r.status === 'skipped' ? 'warn' : 'bad'}>
                        {r.ok ? t('opsEx.other.stSent') : r.status === 'skipped' ? t('opsEx.other.stSkipped') : t('opsEx.other.stFailed')}
                      </Badge>
                      {showDetails && r.cid && <span className="hint">cid: {r.cid}</span>}
                    </Row>
                  </div>
                ))}
              </Stack>
            </Card>
          )}
          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={
              !realSendReady
                ? t('opsEx.other.pend3Gate')
                : t('opsEx.other.pend3Queue')
            }
            readyHint={t('opsEx.other.ready3')}
            finishAction={
              <Button
                size="sm"
                kind="primary"
                busy={publishBatchAction.busy}
                disabled={!realSendReady || readyToSendItems.length === 0}
                onClick={() => setConfirmOpen(true)}
              >
                {publishBatchAction.busy
                  ? t('opsEx.other.sendingBusy')
                  : t('opsEx.other.sendBatchBtn', { n: readyToSendItems.length })}
              </Button>
            }
          />
        </div>
      )}

      <Confirm
        open={confirmOpen}
        title={t('opsEx.other.cfmTitle')}
        body={
          <p>
            {t('opsEx.other.cfmPre')}<strong>{readyToSendItems.length}</strong>{t('opsEx.other.cfmMid')}
            {minInterval}~{maxInterval}{t('opsEx.other.cfmPost')}
          </p>
        }
        confirmLabel={t('opsEx.other.cfmBtn')}
        busy={publishBatchAction.busy}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => void publishBatchAction.run()}
      />
    </Stack>
  )
}
