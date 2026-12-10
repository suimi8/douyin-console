import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useAction } from '../api'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
import { StepWizardBar, StepWizardFooter, type WizardStepDef } from './StepWizard'
import { toast } from './Toast'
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
    '看你发这条{topic}太真实了，刷到直接停下来看完了\n{author}拍得挺有意思，关于{topic}这点确实说到心坎里了',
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
      throw new Error('请先粘贴至少一条抖音视频链接、分享文案或 19 位视频 ID')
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
          errors.push(`${raw.slice(0, 32)}: ${rec.error || '未能识别出视频 ID'}`)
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
        errors.push(`${raw.slice(0, 32)}: ${e instanceof Error ? e.message : '识别失败'}`)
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
      toast.success(`已添加并自动识别 ${addedEntries.length} 条他人视频`)
    }
    if (errors.length > 0) {
      if (addedEntries.length === 0) {
        throw new Error(errors.join('；'))
      }
      toast.warn(`部分链接未识别：${errors.slice(0, 2).join('；')}`)
    }
    return { added: addedEntries.length, errors }
  })

  const searchAction = useAction(async () => {
    const kw = searchKw.trim()
    if (!kw) throw new Error('请输入搜索关键词（例如：金毛、露营、网约车）')
    const res = await api.post<{ ok?: boolean; items?: SearchVideoRow[]; error?: string }>(
      '/api/comment_ai/other_videos/search',
      { keyword: kw, count: 12 },
      undefined,
      30000,
    )
    if (res.ok === false) throw new Error(res.error || '搜索他人视频失败')
    const rows = res.items || []
    setSearchResults(rows)
    if (rows.length === 0) toast.info('暂未搜到相关他人视频，换个关键词试试')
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
          signals: row.title ? ['标题与标签'] : [],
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
      if (!rec.ok) throw new Error(rec.error || '识别失败')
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
      toast.success('已完成该视频画面与内容识别')
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : '识别失败'
      setVideos((prev) =>
        prev.map((v) => (v.aweme_id === awemeId ? { ...v, recognize_error: msg } : v)),
      )
      toast.error(msg)
    } finally {
      setRecognizingIds((prev) => ({ ...prev, [awemeId]: false }))
    }
  }

  const previewBatchAction = useAction(async () => {
    if (videos.length === 0) throw new Error('请先在第 1 步添加至少 1 条他人视频')
    if (replyMode === 'ai_topic' && !topicPrompt.trim()) {
      throw new Error('请先填写「我的提示词 / 角色立场」（例如：爱狗人士）')
    }
    const tpls = templatesText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean)
    if (replyMode === 'template_batch' && tpls.length === 0) {
      throw new Error('请至少填写 1 条评论话术')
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
      throw new Error(res.error || '生成评论预览失败')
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
          comment_error: hit.ok ? '' : hit.error || '生成失败',
        }
      }),
    )
    toast.success(`已为 ${res.ready_count ?? 0} 条他人视频生成观众视角评论预览`)
    return res
  })

  const regenerateSingle = async (v: TargetVideoEntry) => {
    if (!topicPrompt.trim()) {
      toast.warn('请先填写「我的提示词 / 角色立场」')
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
          author: v.author || '网友',
          prompt_override: extraStyle.trim() || undefined,
        },
        undefined,
        45000,
      )
      if (!r.ok) throw new Error(r.error || '重生成失败')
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
      toast.error(e instanceof Error ? e.message : '换一条说法失败')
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
      throw new Error('没有已勾选且已生成正文的待发评论，请先在第 2 步生成预览')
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
      throw new Error(res.error || '评论真发总开关未开启，已拦截发送')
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
      toast.success(`批量发评完成：成功 ${summary.sent} 条${summary.failed ? `，失败 ${summary.failed} 条` : ''}`)
    } else if (summary.failed > 0) {
      const firstErr = summary.results.find((r) => !r.ok && r.error)?.error || ''
      toast.error(
        firstErr
          ? `批量发评未成功（失败 ${summary.failed} 条）：${firstErr}`
          : `批量发评未成功（失败 ${summary.failed} 条），请查看明细`,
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
      title: '添加他人视频并自动识别',
      desc: '粘贴抖音视频链接/ID 或关键词搜全网视频，自动识别画面、标题与热评',
      unlocked: true,
      done: step1Done,
      badge: `${videos.length} 个视频`,
    },
    {
      id: 'compose',
      title: '写提示词 / 话术并预览',
      desc: '用观众视角围绕每条视频内容生成活人短评，逐条审校或换一条说法',
      unlocked: step1Done,
      done: step2Done,
      badge: step2Done ? `已就绪 ${readyToSendItems.length} 条` : '待生成',
      lockReason: '请先在第 1 步添加至少 1 条他人视频',
    },
    {
      id: 'publish',
      title: '安全批量发表公开评论',
      desc: '校验评论真发总闸，按随机安全间隔逐条发送并查看回执',
      unlocked: step2Done,
      done: step3Done,
      badge: realSendReady ? '真发已就绪' : '需开真发开关',
      lockReason: '请先在第 2 步生成并勾选至少 1 条评论预览',
    },
  ]

  return (
    <Stack gap={14}>
      <StepWizardBar
        title="评论他人视频操作流程（观众视角）"
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
      />

      {/* ==================================== 第 1 步：添加并自动识别他人视频 ==================================== */}
      {step === 'collect' && (
        <div className="wiz-panel-stage">
          <SimpleGuideBox
            step={1}
            title="先把你想评论的「别人视频」加进来"
            summary="直接粘贴抖音分享链接或视频 ID（支持一次贴多行），点「添加并自动识别」，系统会自动看懂每条视频的画面和标题；也可以直接搜关键词挑选视频。"
          />

          <Card
            title="🎬 添加目标他人视频"
            subtitle="与「回复自己作品」完全独立，这里只针对其他人的抖音视频发表一级公开评论"
            actions={
              <Row gap={6}>
                <Button
                  size="sm"
                  kind={sourceTab === 'paste' ? 'primary' : 'ghost'}
                  onClick={() => setSourceTab('paste')}
                >
                  🔗 粘贴链接 / 视频 ID
                </Button>
                <Button
                  size="sm"
                  kind={sourceTab === 'search' ? 'primary' : 'ghost'}
                  onClick={() => setSourceTab('search')}
                >
                  🔎 关键词搜全网视频
                </Button>
              </Row>
            }
          >
            {sourceTab === 'paste' ? (
              <Stack gap={10}>
                <Field
                  label="粘贴抖音视频链接、分享文案或 19 位数字视频 ID（每行一条，支持批量）"
                  hint="系统会自动展开短链，并用 AI 视觉看画面 + 提取标题标签 + 抓取热评焦点"
                >
                  <Textarea
                    rows={3}
                    value={pasteInput}
                    onChange={setPasteInput}
                    placeholder={'https://v.douyin.com/...\n或直接粘贴纯数字视频 ID，例如：7713434190134806890'}
                  />
                </Field>
                <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                  <Button
                    kind="primary"
                    busy={addAndRecognizeAction.busy}
                    disabled={!pasteInput.trim()}
                    onClick={() => void addAndRecognizeAction.run()}
                  >
                    {addAndRecognizeAction.busy ? '自动识别画面与内容中...' : '🔍 添加并自动识别视频'}
                  </Button>
                </div>
                {addAndRecognizeAction.error && <ErrorBox error={addAndRecognizeAction.error} />}
              </Stack>
            ) : (
              <Stack gap={12}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                  <div style={{ flex: '1 1 260px' }}>
                    <Field label="搜索全网他人视频关键词">
                      <Input
                        value={searchKw}
                        onChange={setSearchKw}
                        placeholder="例如：金毛、露营装备、网约车日常"
                      />
                    </Field>
                  </div>
                  <Button
                    kind="primary"
                    busy={searchAction.busy}
                    disabled={!searchKw.trim()}
                    onClick={() => void searchAction.run()}
                  >
                    {searchAction.busy ? '搜索中...' : '🔎 搜索他人视频'}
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
                              {row.title || `视频 ${row.aweme_id}`}
                            </div>
                            <div className="hint" style={{ fontSize: 11.5 }}>
                              @{row.author || '未知作者'} · 👍 {row.digg_count ?? 0} · 💬 {row.comment_count ?? 0}
                            </div>
                            <div style={{ marginTop: 2 }}>
                              <Button
                                size="sm"
                                kind={picked ? 'primary' : 'ghost'}
                                onClick={() => toggleSearchPick(row)}
                              >
                                {picked ? '✓ 已加入清单' : '+ 加入待评清单'}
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
            title={`📋 已选他人视频清单（${videos.length} 个）`}
            subtitle="系统将围绕下方每个视频自动识别出的画面与内容分别写评论"
            actions={
              videos.length > 0 ? (
                <Button size="sm" kind="ghost" onClick={() => setVideos([])}>
                  清空清单
                </Button>
              ) : undefined
            }
          >
            {videos.length === 0 ? (
              <Empty
                label="暂未添加他人视频"
                hint="在上方粘贴抖音视频链接/ID，或搜索关键词勾选想要评论的视频"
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
                        <strong style={{ fontSize: 13 }}>{v.author ? `@${v.author}` : `视频 ${v.aweme_id}`}</strong>
                        {v.signals.map((s) => (
                          <Badge key={s} tone="ok">{s}</Badge>
                        ))}
                        {v.signals.length === 0 && <Badge tone="warn">尚未识图（第 2 步会自动识别）</Badge>}
                        {showDetails && <span className="hint" style={{ fontSize: 11 }}>ID: {v.aweme_id}</span>}
                      </div>
                      {v.visual_summary && (
                        <div style={{ fontSize: 12.5 }}>
                          <strong>👁️ 画面识别：</strong>
                          {v.visual_summary}
                        </div>
                      )}
                      {v.title && (
                        <div className="hint" style={{ fontSize: 12 }}>
                          <strong>📝 标题：</strong>
                          {v.title}
                        </div>
                      )}
                      {v.hot_comments.length > 0 && (
                        <div className="hint" style={{ fontSize: 11.5 }}>
                          <strong>💬 评论区热议：</strong>
                          {v.hot_comments.join(' / ')}
                        </div>
                      )}
                      {v.recognize_error && (
                        <div style={{ fontSize: 12, color: '#ef4444' }}>识别提示：{v.recognize_error}</div>
                      )}
                    </div>
                    <Row gap={6}>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={Boolean(recognizingIds[v.aweme_id])}
                        onClick={() => void recognizeOne(v.aweme_id, true)}
                      >
                        🔍 识图
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => setVideos((prev) => prev.filter((x) => x.aweme_id !== v.aweme_id))}
                      >
                        移除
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
            pendingHint="请先添加至少 1 条他人视频"
            readyHint={`已选 ${videos.length} 条他人视频，可前往第 2 步填写提示词并生成评论预览`}
          />
        </div>
      )}

      {/* ==================================== 第 2 步：提示词/话术与逐条预览 ==================================== */}
      {step === 'compose' && (
        <div className="wiz-panel-stage">
          <SimpleGuideBox
            step={2}
            title="告诉我你的角色/提示词，先预览再发送"
            summary="填好你的身份或想聊的方向（例如「爱狗人士」），点「一键生成全部评论预览」，系统会以活人观众口吻围绕每条视频内容写评，不满意随时点「换一条说法」或直接手改。"
          />

          <Card
            title="✍️ 观众视角提示词 / 话术配置"
            subtitle="本配置仅用于「给别人视频发评论」，不会影响你「回复自己作品」的博主回复人设"
            actions={
              <Row gap={6}>
                <Button
                  size="sm"
                  kind={replyMode === 'ai_topic' ? 'primary' : 'ghost'}
                  onClick={() => setReplyMode('ai_topic')}
                >
                  🤖 AI 围绕视频自动写评（推荐）
                </Button>
                <Button
                  size="sm"
                  kind={replyMode === 'template_batch' ? 'primary' : 'ghost'}
                  onClick={() => setReplyMode('template_batch')}
                >
                  📝 主题话术库轮播
                </Button>
              </Row>
            }
          >
            <Stack gap={12}>
              {replyMode === 'ai_topic' ? (
                <>
                  {!llmReady && (
                    <ErrorBox error={new Error('AI 模型尚未就绪，请先前往「AI 反代网关中心」启动服务或改用话术库轮播')} />
                  )}
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 10 }}>
                    <Field
                      label="我的提示词 / 角色立场（必填）"
                      hint="例如：爱狗人士、宝妈、同城车友、自然夸细节"
                    >
                      <Input
                        value={topicPrompt}
                        onChange={setTopicPrompt}
                        placeholder="例如：爱狗人士"
                      />
                    </Field>
                    <Field
                      label="补充语气要求（可选）"
                      hint="例如：带点幽默调侃、简短一点不超过 25 字"
                    >
                      <Input
                        value={extraStyle}
                        onChange={setExtraStyle}
                        placeholder="留空则默认亲切接地气的活人网友口吻"
                      />
                    </Field>
                  </div>
                </>
              ) : (
                <>
                  <Field label="评论主题（可选，供 {topic} 变量替换）">
                    <Input value={topicPrompt} onChange={setTopicPrompt} placeholder="例如：萌宠养狗日常" />
                  </Field>
                  <Field
                    label="主题话术库（每行一条，支持 {topic} / {author} / {title} 变量）"
                    hint="系统按顺序轮播分配到各条视频，并自动做安全合规复检"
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
                    ? '自动识别并生成活人评论中...'
                    : `✨ 为全部 ${videos.length} 条视频生成评论预览`}
                </Button>
              </div>
              {previewBatchAction.error && <ErrorBox error={previewBatchAction.error} />}
            </Stack>
          </Card>

          {/* 逐条视频评论预览与微调 */}
          <Card
            title={`💬 逐条评论预览与确认（已就绪 ${readyToSendItems.length} / ${videos.length} 条）`}
            subtitle="每条都可在线微调或单独点「🔄 换一条说法」，确认自然像真人后再进入第 3 步发送"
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
                        {v.visual_summary || v.title || `视频 ${v.aweme_id}`}
                      </div>
                    </div>
                    {replyMode === 'ai_topic' && (
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={regeneratingId === v.aweme_id}
                        onClick={() => void regenerateSingle(v)}
                      >
                        🔄 换一条说法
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
                    placeholder="点击上方「生成评论预览」自动生成，也可直接手动填写评论正文..."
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
            pendingHint="请先点击上方按钮为至少 1 条视频生成评论预览"
            readyHint={`已备好 ${readyToSendItems.length} 条评论，可前往第 3 步执行安全批量发送`}
          />
        </div>
      )}

      {/* ==================================== 第 3 步：安全批量发送 ==================================== */}
      {step === 'publish' && (
        <div className="wiz-panel-stage">
          <SimpleGuideBox
            step={3}
            title="核对真发开关后一键批量发送"
            summary="系统会按随机安全间隔逐条向目标他人视频发表公开评论，每条结果实时展示；如未开启「评论真实发送」总开关，点下方按钮可一键放行。"
          />

          <Card
            title="🚀 批量发表他人视频公开评论"
            subtitle={`待发清单：${readyToSendItems.length} 条已勾选并确认正文的评论`}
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
                    <span>🟢 <strong>评论真实发送总开关已开启</strong>：确认后将向选中的他人视频发表真实公开评论。</span>
                  ) : (
                    <span>🛡️ <strong>当前为演练拦截态</strong>（评论真实发送总开关未开），需先开启总开关才能真正发出评论。</span>
                  )}
                </div>
                {!realSendReady && canEnableRealSend && onEnableRealSend && (
                  <Button
                    size="sm"
                    kind="primary"
                    busy={enablingRealSend}
                    onClick={onEnableRealSend}
                  >
                    {enablingRealSend ? '正在开启...' : '立即开启「评论真实发送」'}
                  </Button>
                )}
                {!realSendReady && !canEnableRealSend && (
                  <Badge tone="warn">需管理员开启全局「评论真实发送」</Badge>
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
                    <strong>🛡️ 防掉线保护：当前账号缺少协议发评 EC 私钥（Cookie 导入不含本地私钥）</strong>
                    <div style={{ marginTop: 3, fontSize: 12.5, color: 'var(--fg2)' }}>
                      {protocolCommentReason || '为防止纯协议发评触发抖音风控踢线，系统会在发送前自动拦截；请使用「扫码登录」重新登录以自动获取完整 TicketGuard 私钥。'}
                    </div>
                  </div>
                  <Link className="btn btn-primary btn-sm" to="/user/accounts">
                    🔑 去「托管抖音账号」扫码登录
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
                    ⚠️ <strong>当前抖音账号网页登录态已失效或降级</strong>，真实发表评论会被抖音拦截，请先重新扫码或更新 Cookie。
                  </span>
                  <Link className="btn btn-primary btn-sm" to="/user/accounts">
                    🔑 去重新扫码登录
                  </Link>
                </div>
              )}

              {showDetails && (
                <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                  <div style={{ width: 140 }}>
                    <Field label="最小随机间隔 (秒)">
                      <Input type="number" value={minInterval} onChange={setMinInterval} />
                    </Field>
                  </div>
                  <div style={{ width: 140 }}>
                    <Field label="最大随机间隔 (秒)">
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
                  ← 返回修改文案
                </Button>
                <Button
                  kind="primary"
                  busy={publishBatchAction.busy}
                  disabled={!realSendReady || readyToSendItems.length === 0}
                  onClick={() => setConfirmOpen(true)}
                >
                  {publishBatchAction.busy
                    ? '安全间隔逐条发送中...'
                    : `🚀 确认并批量发表评论（${readyToSendItems.length} 条）`}
                </Button>
              </div>
              {publishBatchAction.error && <ErrorBox error={publishBatchAction.error} />}
              {publishSummary && publishSummary.failed > 0 && (() => {
                const firstErr = publishSummary.results.find((r) => !r.ok && r.error)?.error || ''
                const needRelogin = /未登录|登录态已失效|Cookie|扫码|踢线|403|私钥|TicketGuard|防掉线/.test(firstErr)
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
                        ❌ 本轮发送失败 {publishSummary.failed} 条
                      </strong>
                      {firstErr && <div style={{ marginTop: 3, color: 'var(--fg)' }}>{firstErr}</div>}
                    </div>
                    {needRelogin && (
                      <Link className="btn btn-primary btn-sm" to="/user/accounts">
                        🔑 去「托管抖音账号」重新扫码
                      </Link>
                    )}
                  </div>
                )
              })()}
            </Stack>
          </Card>

          {publishSummary && (
            <Card
              title={`📊 本轮批量发评结果（成功 ${publishSummary.sent} · 失败 ${publishSummary.failed} · 跳过 ${publishSummary.skipped}）`}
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
                        {r.ok ? '已发送' : r.status === 'skipped' ? '已跳过' : '失败'}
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
                ? '请先绑定有效抖音账号并确保评论闸门开启'
                : '请先在上一步勾选并生成至少 1 条待发表评论'
            }
            readyHint="所有前置条件已就绪，点击右侧按钮即可按安全间隔批量发评"
            finishAction={
              <Button
                size="sm"
                kind="primary"
                busy={publishBatchAction.busy}
                disabled={!realSendReady || readyToSendItems.length === 0}
                onClick={() => setConfirmOpen(true)}
              >
                {publishBatchAction.busy
                  ? '安全间隔逐条发送中...'
                  : `🚀 确认并批量发表评论（${readyToSendItems.length} 条）`}
              </Button>
            }
          />
        </div>
      )}

      <Confirm
        open={confirmOpen}
        title="确认向他人视频发表公开评论"
        body={
          <p>
            即将使用当前抖音号向 <strong>{readyToSendItems.length}</strong> 个他人视频依次发表公开评论（每条随机间隔{' '}
            {minInterval}~{maxInterval} 秒），请确认文案无误。
          </p>
        }
        confirmLabel="确认发送"
        busy={publishBatchAction.busy}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => void publishBatchAction.run()}
      />
    </Stack>
  )
}
