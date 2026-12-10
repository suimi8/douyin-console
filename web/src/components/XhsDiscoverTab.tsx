// 小红书全协议「爆文搜索 · 热点发现 · 评论区 AI 互动」工作台页签。
// 复用后端 XYS_ + mnsv2 签名协议，支持：
//   1. 站内关键词搜爆文（综合/最热/最新、图文/视频筛选）；
//   2. 频道热门发现流（推荐/穿搭/美食/彩妆/家居/职场/旅行/健身）；
//   3. 一键将任意爆文送入「笔记版式」拆解仿写；
//   4. 协议拉取任意笔记评论区 + AI 生成高情商回复 + 协议直接发送评论/回复。

import { useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api } from '../api'
import { useAccount } from '../AccountContext'
import { toast } from './Toast'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from './StepWizard'
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorBox,
  Input,
  Mono,
  Select,
  Stack,
  Textarea,
  fmtTime,
} from './ui'

type XhsDiscoverStep = 'search' | 'pick' | 'draft' | 'send'

const XHS_DISCOVER_FLOW_KEY = 'xhs.discover_engage'

const STEP_SUBTITLES: Record<XhsDiscoverStep, string> = {
  search: '通过 XYS_ + mnsv2 签名协议关键词搜爆文，或按 11 个热门频道拉取实时发现流',
  pick: '在爆文列表中挑选目标笔记：可直接一键「✨ 仿写」，或点击「💬 进入评论截流」进入评论互动',
  draft: '实时采集目标笔记评论区，选定要回复的评论对象并使用 AI 生成或手动起草高情商回复',
  send: '核验当前绑定的小红书托管账号与回复正文预览，确认无误后通过协议直接发表评论',
}

export interface XhsFeedNote {
  note_id: string
  xsec_token: string
  title: string
  type: string
  cover: string
  url: string
  author: { uid: string; name: string; avatar: string }
  liked_count: string
}

interface XhsCommentItem {
  id: string
  content: string
  nickname: string
  user_id: string
  avatar: string
  ip_location: string
  like_count: string
  create_time: number
  sub_comments: {
    id: string
    content: string
    nickname: string
    like_count: string
  }[]
}

const CATEGORIES = ['推荐', '穿搭', '美食', '彩妆', '家居', '职场', '情感', '影视', '旅行', '健身', '游戏']

const SORT_OPTIONS = [
  { value: 'general', label: '综合排序' },
  { value: 'popularity_descending', label: '热度最高（点赞优先）' },
  { value: 'time_descending', label: '最新发布' },
]

const TYPE_OPTIONS = [
  { value: '0', label: '全部类型' },
  { value: '2', label: '仅图文笔记' },
  { value: '1', label: '仅视频笔记' },
]

function safeHttpUrl(raw: unknown): string {
  const s = typeof raw === 'string' ? raw.trim() : ''
  if (!s) return ''
  if (/^https?:\/\//i.test(s)) return s
  if (s.startsWith('//')) return `https:${s}`
  return ''
}

function toErr(err: unknown, fallback: string): ApiError {
  if (err instanceof ApiError) return err
  const msg = err instanceof Error ? err.message : fallback
  return new ApiError(0, msg, [msg], 'server')
}

export default function XhsDiscoverTab(props: {
  onAdoptNote: (note: XhsFeedNote) => void
}) {
  const navigate = useNavigate()
  const { accounts, activeAccountId } = useAccount()
  const activeAccount =
    accounts.find((a) => a.account_id === activeAccountId) ?? accounts[0] ?? null

  const [flowMode, setFlowMode] = useStepFlowMode(XHS_DISCOVER_FLOW_KEY, 'sequential')
  const [step, setStep] = useState<XhsDiscoverStep>('search')

  const [keyword, setKeyword] = useState('')
  const [sort, setSort] = useState('popularity_descending')
  const [noteType, setNoteType] = useState('0')
  const [category, setCategory] = useState('推荐')
  const [busy, setBusy] = useState(false)
  const [feedBusy, setFeedBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [notes, setNotes] = useState<XhsFeedNote[]>([])
  const [listLabel, setListLabel] = useState('')
  const [adoptedNoteId, setAdoptedNoteId] = useState('')

  // 评论区采集、起草与协议发评状态
  const [commentNote, setCommentNote] = useState<XhsFeedNote | null>(null)
  const [comments, setComments] = useState<XhsCommentItem[]>([])
  const [commentsBusy, setCommentsBusy] = useState(false)
  const [commentsErr, setCommentsErr] = useState<ApiError | null>(null)
  const [replyTargetId, setReplyTargetId] = useState('')
  const [replyTargetName, setReplyTargetName] = useState('')
  const [replyDraft, setReplyDraft] = useState('')
  const [replyAiBusy, setReplyAiBusy] = useState(false)
  const [sendBusy, setSendBusy] = useState(false)
  const [lastSentOk, setLastSentOk] = useState(false)
  const [lastSentSummary, setLastSentSummary] = useState('')

  const handleSearch = async (e?: FormEvent) => {
    if (e) e.preventDefault()
    const kw = keyword.trim()
    if (!kw) return
    setBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ ok: boolean; notes?: XhsFeedNote[]; error?: string; hint?: string }>(
        '/api/platforms/xiaohongshu/protocol/search',
        {
          keyword: kw,
          account_id: activeAccount?.account_id || undefined,
          sort,
          note_type: Number(noteType) || 0,
          page: 1,
          page_size: 20,
        },
        undefined,
        60000,
      )
      if (!r.ok) {
        throw new Error(r.error || r.hint || '站内搜索未返回结果')
      }
      const list = Array.isArray(r.notes) ? r.notes : []
      setNotes(list)
      setListLabel(`关键词「${kw}」站内搜索结果`)
      toast.success(`协议搜索命中 ${list.length} 篇小红书笔记`)
      if (list.length > 0) {
        setStep('pick')
      }
    } catch (ex) {
      setErr(toErr(ex, '站内搜索失败'))
    } finally {
      setBusy(false)
    }
  }

  const handleLoadFeed = async (cat: string) => {
    setCategory(cat)
    setFeedBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ ok: boolean; notes?: XhsFeedNote[]; error?: string }>(
        '/api/platforms/xiaohongshu/protocol/homefeed',
        {
          category: cat,
          account_id: activeAccount?.account_id || undefined,
          num: 20,
        },
        undefined,
        60000,
      )
      if (!r.ok) throw new Error(r.error || '拉取频道热点失败')
      const list = Array.isArray(r.notes) ? r.notes : []
      setNotes(list)
      setListLabel(`「${cat}」频道热门发现`)
      if (list.length > 0) {
        setStep('pick')
      }
    } catch (ex) {
      setErr(toErr(ex, '拉取频道热点失败'))
    } finally {
      setFeedBusy(false)
    }
  }

  const fetchComments = async (note: XhsFeedNote) => {
    setCommentsErr(null)
    setCommentsBusy(true)
    try {
      const r = await api.get<{ ok: boolean; comments?: XhsCommentItem[]; error?: string }>(
        '/api/platforms/xiaohongshu/protocol/comments',
        {
          note_id: note.note_id,
          xsec_token: note.xsec_token || '',
          account_id: activeAccount?.account_id || undefined,
        },
        45000,
      )
      if (!r.ok) throw new Error(r.error || '拉取评论区失败')
      setComments(Array.isArray(r.comments) ? r.comments : [])
    } catch (ex) {
      setCommentsErr(toErr(ex, '采集评论区失败'))
    } finally {
      setCommentsBusy(false)
    }
  }

  const openComments = async (note: XhsFeedNote) => {
    setCommentNote(note)
    setComments([])
    setReplyTargetId('')
    setReplyTargetName('')
    setReplyDraft('')
    setLastSentOk(false)
    setLastSentSummary('')
    setStep('draft')
    await fetchComments(note)
  }

  const handleAdopt = (note: XhsFeedNote) => {
    setAdoptedNoteId(note.note_id)
    props.onAdoptNote(note)
  }

  const handleAiDraftReply = async (commentText: string, commentId?: string, authorName?: string) => {
    if (commentId) {
      setReplyTargetId(commentId)
      setReplyTargetName(authorName || '该评论')
    }
    setReplyAiBusy(true)
    try {
      const r = await api.post<{ ok: boolean; reply?: string }>(
        '/api/platforms/xiaohongshu/studio/comment_reply',
        {
          note_title: commentNote?.title || '',
          comment_text: commentText,
          tone: '真诚热情',
        },
        undefined,
        45000,
      )
      if (r.reply) {
        setReplyDraft(r.reply)
        setLastSentOk(false)
      }
    } catch (ex) {
      toast.error(ex instanceof Error ? ex.message : 'AI 生成回复失败')
    } finally {
      setReplyAiBusy(false)
    }
  }

  const handleSendComment = async () => {
    if (!commentNote) {
      toast.warn('请先选定目标爆文笔记')
      return
    }
    const txt = replyDraft.trim()
    if (!txt) {
      toast.warn('请先输入或 AI 生成评论正文')
      return
    }
    if (!activeAccount) {
      toast.warn('协议发表评论需先前往「托管账号 → 小红书」绑定小红书账号')
      return
    }
    setSendBusy(true)
    setCommentsErr(null)
    try {
      const r = await api.post<{ ok: boolean; detail?: string }>(
        '/api/platforms/xiaohongshu/protocol/comment',
        {
          note_id: commentNote.note_id,
          content: txt,
          target_comment_id: replyTargetId,
          account_id: activeAccount.account_id,
        },
        undefined,
        45000,
      )
      if (r.ok) {
        toast.success(r.detail || '协议评论发送成功')
        const targetInfo = replyTargetId ? `回复 @${replyTargetName}` : '发表一级公开评论'
        setLastSentOk(true)
        setLastSentSummary(
          `已通过账号「${activeAccount.label || activeAccount.account_id}」向《${commentNote.title || commentNote.note_id}》${targetInfo}：${txt.slice(0, 60)}${txt.length > 60 ? '…' : ''}`,
        )
        setReplyDraft('')
        setReplyTargetId('')
        setReplyTargetName('')
        void fetchComments(commentNote)
      } else {
        toast.warn(r.detail || '评论未发送成功')
      }
    } catch (ex) {
      setCommentsErr(toErr(ex, '协议发送评论失败'))
    } finally {
      setSendBusy(false)
    }
  }

  const hasDraft = replyDraft.trim().length > 0
  const canSend = Boolean(activeAccount && commentNote && hasDraft)

  const steps = useMemo<WizardStepDef<XhsDiscoverStep>[]>(
    () => [
      {
        id: 'search',
        title: '检索爆文或浏览频道',
        desc: notes.length > 0 ? `已拉取 ${notes.length} 篇小红书笔记` : '关键词协议搜爆文或点击频道发现流',
        done: notes.length > 0,
        unlocked: true,
        badge: notes.length > 0 ? `${notes.length} 篇` : '待检索',
      },
      {
        id: 'pick',
        title: '筛选目标爆文',
        desc: commentNote
          ? `已选评论目标：${(commentNote.title || commentNote.note_id).slice(0, 14)}`
          : adoptedNoteId
            ? '已送入笔记版式仿写'
            : '挑选高赞爆文进行仿写或评论截流',
        done: Boolean(commentNote || adoptedNoteId),
        unlocked: notes.length > 0,
        lockReason: '请先在第 1 步通过关键词或频道拉取爆文列表',
        badge: commentNote ? '已选目标' : adoptedNoteId ? '已仿写' : notes.length > 0 ? '待筛选' : '待前置',
      },
      {
        id: 'draft',
        title: '采集评论与 AI 生成回复',
        desc: hasDraft
          ? `回复草稿已就绪 (${replyDraft.trim().length} 字)`
          : commentNote
            ? `已采集 ${comments.length} 条评论，起草回复`
            : '拉取目标笔记评论区并 AI 起草高情商回复',
        done: hasDraft,
        unlocked: Boolean(commentNote),
        lockReason: '请先在第 2 步点击任意爆文的「💬 进入评论截流」选定目标笔记',
        badge: hasDraft ? `${replyDraft.trim().length}字` : comments.length > 0 ? `${comments.length} 条` : '待起草',
      },
      {
        id: 'send',
        title: '核验小红书账号并协议发评',
        desc: lastSentOk
          ? '协议评论已发送成功'
          : activeAccount
            ? `将使用 ${activeAccount.label || activeAccount.account_id} 发送`
            : '需先绑定小红书托管账号后发评',
        done: Boolean(lastSentOk),
        unlocked: Boolean((commentNote && hasDraft) || lastSentOk),
        lockReason: !commentNote
          ? '请先在第 2 步选定目标爆文'
          : '请先在第 3 步输入或 AI 生成评论回复内容',
        badge: lastSentOk ? '已发送' : activeAccount ? '账号就绪' : '未绑号',
      },
    ],
    [notes.length, commentNote, adoptedNoteId, hasDraft, replyDraft, comments.length, lastSentOk, activeAccount],
  )

  const activeIdx = Math.max(0, steps.findIndex((s) => s.id === step))
  const curStep = steps[activeIdx] ?? steps[0]

  const pendingHint =
    step === 'search'
      ? '输入关键词点击「🔍 协议搜爆文」，或任选下方 11 个频道拉取热点爆文'
      : step === 'pick'
        ? '点击任意爆文卡片的「✨ 仿写」或「💬 进入评论截流」进入下一步'
        : step === 'draft'
          ? !commentNote
            ? '请先返回第 2 步点击「💬 进入评论截流」选定目标爆文'
            : '在上方起草回复正文，或点击评论旁的「✨ AI 写回复」生成草稿'
          : !activeAccount
            ? '请先前往「托管账号 → 小红书」绑定账号后再协议发评'
            : !canSend
              ? '请先补齐目标爆文与评论回复内容'
              : '核对回复预览无误后，点击「🚀 协议发送评论」完成互动'

  const readyHint =
    step === 'search'
      ? `已获取 ${notes.length} 篇小红书笔记，点击进入第 2 步筛选目标爆文`
      : step === 'pick'
        ? commentNote
          ? '已选定评论截流目标，点击进入第 3 步采集评论与 AI 生成回复'
          : '已送入仿写，如需评论截流请点击某篇笔记的「💬 进入评论截流」'
        : step === 'draft'
          ? '回复草稿已就绪，点击进入第 4 步核验账号并协议发送'
          : '评论已通过协议发送成功，可返回第 3 步继续回复或换一篇爆文'

  const commentCoverUrl = commentNote ? safeHttpUrl(commentNote.cover) : ''
  const commentLinkUrl = commentNote ? safeHttpUrl(commentNote.url) : ''

  return (
    <Stack gap={14}>
      <StepWizardBar
        title="小红书爆文发现与评论截流向导"
        steps={steps}
        activeId={step}
        onChange={setStep}
        flowKey={XHS_DISCOVER_FLOW_KEY}
        mode={flowMode}
        onModeChange={setFlowMode}
      />

      <StepStageBanner
        stepNumber={activeIdx + 1}
        title={curStep.title}
        subtitle={STEP_SUBTITLES[step]}
        actions={
          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
            <Badge tone={activeAccount ? 'ok' : 'warn'}>
              {activeAccount
                ? `📕 小红书账号：${activeAccount.label || activeAccount.account_id}`
                : '⚠️ 未绑定小红书账号'}
            </Badge>
            {!activeAccount && (
              <Button
                size="sm"
                kind="primary"
                onClick={() => navigate('/user/accounts/xiaohongshu')}
              >
                去绑定账号 →
              </Button>
            )}
          </div>
        }
      />

      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      {/* 第 1 步：检索爆文或浏览频道 */}
      {step === 'search' && (
        <Card
          title="🔥 协议爆文搜索 & 频道热点雷达（XYS_ + mnsv2 实时协议）"
          subtitle="直接通过签名协议搜索小红书高赞爆文或抓取 11 个频道热门发现流，拉取后自动进入第 2 步筛选"
          actions={
            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <Badge tone={activeAccount ? 'ok' : 'warn'}>
                {activeAccount
                  ? `已绑号 · ${activeAccount.label || activeAccount.account_id}`
                  : '未绑号（部分搜索/发评受限）'}
              </Badge>
              {!activeAccount && (
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={() => navigate('/user/accounts/xiaohongshu')}
                >
                  绑定小红书账号 →
                </Button>
              )}
            </div>
          }
        >
          <Stack gap={12}>
            <form onSubmit={handleSearch}>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <div style={{ flex: '1 1 240px' }}>
                  <Input
                    value={keyword}
                    onChange={setKeyword}
                    placeholder="输入关键词搜小红书爆文，如：出租屋改造 / AI 提效 / 减脂餐"
                    disabled={busy}
                  />
                </div>
                <div style={{ width: 170 }}>
                  <Select value={sort} onChange={setSort} options={SORT_OPTIONS} disabled={busy} />
                </div>
                <div style={{ width: 130 }}>
                  <Select value={noteType} onChange={setNoteType} options={TYPE_OPTIONS} disabled={busy} />
                </div>
                <Button type="submit" size="sm" kind="primary" busy={busy} disabled={!keyword.trim()}>
                  🔍 协议搜爆文
                </Button>
              </div>
            </form>

            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <span className="muted" style={{ fontSize: 12 }}>频道热点发现（11 个频道）：</span>
              {CATEGORIES.map((cat) => (
                <Button
                  key={cat}
                  size="sm"
                  kind={category === cat && listLabel.includes(cat) ? 'primary' : 'ghost'}
                  busy={feedBusy && category === cat}
                  onClick={() => void handleLoadFeed(cat)}
                >
                  {cat}
                </Button>
              ))}
            </div>

            {notes.length > 0 && (
              <div
                className="hstack"
                style={{
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 8,
                  padding: '9px 12px',
                  borderRadius: 9,
                  background: 'rgba(16,185,129,0.08)',
                  border: '1px solid rgba(16,185,129,0.28)',
                  fontSize: 12.5,
                }}
              >
                <span>
                  ✓ 已就绪：<strong>{listLabel || '爆文列表'}</strong>（共 {notes.length} 篇笔记）
                </span>
                <Button size="sm" kind="primary" onClick={() => setStep('pick')}>
                  进入第 2 步筛选目标爆文 →
                </Button>
              </div>
            )}
          </Stack>
        </Card>
      )}

      {/* 第 2 步：筛选目标爆文 */}
      {step === 'pick' && (
        <Stack gap={12}>
          {notes.length === 0 && (
            <div
              className="hstack"
              style={{
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 8,
                padding: '9px 12px',
                borderRadius: 9,
                background: 'rgba(245,158,11,0.09)',
                border: '1px solid rgba(245,158,11,0.35)',
                fontSize: 12.5,
              }}
            >
              <span>⚠️ 前置提醒：尚未检索爆文或拉取频道热点列表，请先在第 1 步获取笔记。</span>
              <Button size="sm" kind="primary" onClick={() => setStep('search')}>
                前往第 1 步检索爆文 →
              </Button>
            </div>
          )}

          <Card
            title={listLabel ? `${listLabel}（共 ${notes.length} 篇）` : '爆文与热点列表'}
            subtitle="点击「✨ 仿写」立即送入笔记版式拆解；点击「💬 进入评论截流」采集评论区并推进到第 3 步"
            actions={
              <Button size="sm" kind="ghost" onClick={() => setStep('search')}>
                ↻ 换关键词 / 频道重搜
              </Button>
            }
          >
            {notes.length === 0 ? (
              <Empty
                label="暂无爆文结果，请先返回第 1 步输入关键词搜索或点击频道拉取热门笔记"
                hint="提示：绑定已登录的小红书账号后，站内关键词搜索命中率更高且可直接使用协议评论互动。"
              />
            ) : (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))',
                  gap: 12,
                }}
              >
                {notes.map((n) => {
                  const coverUrl = safeHttpUrl(n.cover)
                  const linkUrl = safeHttpUrl(n.url)
                  const isSelectedComment = commentNote?.note_id === n.note_id
                  const isAdopted = adoptedNoteId === n.note_id
                  return (
                    <div
                      key={n.note_id}
                      style={{
                        borderRadius: 12,
                        border: isSelectedComment
                          ? '2px solid var(--accent)'
                          : '1px solid var(--line)',
                        background: 'var(--bg2)',
                        overflow: 'hidden',
                        display: 'flex',
                        flexDirection: 'column',
                      }}
                    >
                      <div style={{ position: 'relative', aspectRatio: '3 / 4', background: 'var(--bg3)' }}>
                        {coverUrl ? (
                          <img
                            src={coverUrl}
                            alt={n.title || '封面'}
                            referrerPolicy="no-referrer"
                            style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                          />
                        ) : (
                          <div className="muted" style={{ padding: 20, textAlign: 'center', fontSize: 12 }}>无封面</div>
                        )}
                        {(isSelectedComment || isAdopted) && (
                          <span
                            style={{
                              position: 'absolute',
                              top: 8,
                              left: 8,
                              background: 'rgba(16,185,129,0.9)',
                              color: '#fff',
                              fontSize: 11,
                              fontWeight: 600,
                              padding: '2px 7px',
                              borderRadius: 999,
                            }}
                          >
                            {isSelectedComment ? '已选评论目标' : '已送入仿写'}
                          </span>
                        )}
                        <span
                          style={{
                            position: 'absolute',
                            bottom: 8,
                            right: 8,
                            background: 'rgba(0,0,0,0.62)',
                            color: '#fff',
                            fontSize: 11,
                            padding: '2px 7px',
                            borderRadius: 999,
                          }}
                        >
                          ❤️ {n.liked_count || '0'}
                        </span>
                      </div>
                      <div style={{ padding: 10, display: 'flex', flexDirection: 'column', gap: 6, flex: 1 }}>
                        <div
                          className="clamp-2"
                          style={{ fontSize: 13, fontWeight: 600, lineHeight: 1.4, minHeight: 36 }}
                        >
                          {n.title || '（无标题笔记）'}
                        </div>
                        <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 11.5 }}>
                          <span className="muted clamp-1">{n.author?.name || '小红书博主'}</span>
                          <Badge tone="neutral">{n.type === 'video' ? '视频' : '图文'}</Badge>
                        </div>
                        <div className="hstack" style={{ gap: 6, marginTop: 'auto', paddingTop: 6, flexWrap: 'wrap' }}>
                          <Button size="sm" kind="primary" onClick={() => handleAdopt(n)}>
                            ✨ 仿写
                          </Button>
                          <Button size="sm" onClick={() => void openComments(n)}>
                            💬 进入评论截流
                          </Button>
                          {linkUrl && (
                            <a
                              href={linkUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="btn btn-ghost btn-sm"
                            >
                              原帖 ↗
                            </a>
                          )}
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </Card>
        </Stack>
      )}

      {/* 第 3 步：采集评论与 AI 生成回复 */}
      {step === 'draft' && (
        <Stack gap={12}>
          {!commentNote && (
            <div
              className="hstack"
              style={{
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 8,
                padding: '9px 12px',
                borderRadius: 9,
                background: 'rgba(245,158,11,0.09)',
                border: '1px solid rgba(245,158,11,0.35)',
                fontSize: 12.5,
              }}
            >
              <span>⚠️ 前置提醒：尚未选定要截流互动的目标爆文，请先选定一篇小红书笔记。</span>
              <div className="hstack" style={{ gap: 6 }}>
                {notes.length === 0 && (
                  <Button size="sm" kind="ghost" onClick={() => setStep('search')}>
                    去第 1 步检索爆文
                  </Button>
                )}
                <Button size="sm" kind="primary" onClick={() => setStep(notes.length > 0 ? 'pick' : 'search')}>
                  {notes.length > 0 ? '去第 2 步筛选爆文 →' : '先去检索爆文 →'}
                </Button>
              </div>
            </div>
          )}

          {commentsErr && <ErrorBox error={commentsErr} onClose={() => setCommentsErr(null)} />}

          {commentNote && (
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
                flexWrap: 'wrap',
                padding: '10px 12px',
                borderRadius: 11,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
              }}
            >
              <div className="hstack" style={{ gap: 10, minWidth: 0, flex: '1 1 260px' }}>
                {commentCoverUrl && (
                  <img
                    src={commentCoverUrl}
                    alt={commentNote.title || '封面'}
                    referrerPolicy="no-referrer"
                    style={{
                      width: 44,
                      height: 58,
                      borderRadius: 7,
                      objectFit: 'cover',
                      flexShrink: 0,
                      border: '1px solid var(--line)',
                    }}
                  />
                )}
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: 13.5, fontWeight: 700, color: 'var(--fg)' }} className="clamp-1">
                    {commentNote.title || '（无标题笔记）'}
                  </div>
                  <div className="hstack muted" style={{ gap: 8, fontSize: 12, flexWrap: 'wrap', marginTop: 3 }}>
                    <span>博主：{commentNote.author?.name || '小红书博主'}</span>
                    <span>❤️ {commentNote.liked_count || '0'}</span>
                    <Mono>{commentNote.note_id}</Mono>
                  </div>
                </div>
              </div>
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" busy={commentsBusy} onClick={() => void fetchComments(commentNote)}>
                  ↻ 刷新评论区
                </Button>
                <Button size="sm" kind="ghost" onClick={() => setStep('pick')}>
                  更换目标爆文
                </Button>
                {commentLinkUrl && (
                  <a
                    href={commentLinkUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="btn btn-ghost btn-sm"
                  >
                    原帖 ↗
                  </a>
                )}
              </div>
            </div>
          )}

          {/* 回复草稿起草区 */}
          <Card
            title="✍️ 回复草稿与 AI 高情商生成"
            subtitle="可直接让 AI 针对爆文主题或某条精准评论生成拟人回复，完成后前往第 4 步核验发评"
          >
            <Stack gap={10}>
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12.5 }}>
                <span>
                  {replyTargetId ? (
                    <>当前回复对象：<strong>@{replyTargetName}</strong>（子评论回复）</>
                  ) : (
                    <>当前发表模式：<strong>一级公开评论</strong></>
                  )}
                </span>
                {replyTargetId && (
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => {
                      setReplyTargetId('')
                      setReplyTargetName('')
                    }}
                  >
                    改为一级评论
                  </Button>
                )}
              </div>

              <Textarea
                rows={3}
                value={replyDraft}
                onChange={(v) => {
                  setReplyDraft(v)
                  setLastSentOk(false)
                }}
                placeholder="输入评论/回复内容，或点击下方任意评论旁的「✨ AI 写回复」..."
                disabled={sendBusy}
              />

              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <span className="muted" style={{ fontSize: 12 }}>
                  当前字数：{replyDraft.trim().length} 字
                </span>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    busy={replyAiBusy}
                    disabled={!commentNote}
                    onClick={() => void handleAiDraftReply(commentNote?.title || '好实用的分享')}
                  >
                    ✨ AI 生成评论
                  </Button>
                  <Button
                    size="sm"
                    kind="primary"
                    disabled={!commentNote || !hasDraft}
                    onClick={() => setStep('send')}
                  >
                    前往第 4 步核验发评 →
                  </Button>
                </div>
              </div>
            </Stack>
          </Card>

          {/* 采集到的评论列表 */}
          <Card
            title={`💬 已采集评论区（${comments.length} 条）`}
            subtitle="点击任意评论的「✨ AI 写回复」可自动定位目标评论并生成贴合语境的回复草稿"
          >
            {commentsBusy ? (
              <div className="muted" style={{ textAlign: 'center', padding: 20 }}>正在协议拉取评论区…</div>
            ) : comments.length === 0 ? (
              <Empty
                label={commentNote ? '暂无评论或需登录账号后拉取' : '请先选定目标爆文后采集评论区'}
                hint="绑定已登录的小红书账号后可采集完整评论与子回复。"
              />
            ) : (
              <div style={{ maxHeight: 380, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8 }}>
                {comments.map((c) => {
                  const isPicked = replyTargetId === c.id
                  return (
                    <div
                      key={c.id}
                      style={{
                        padding: '10px 12px',
                        borderRadius: 10,
                        border: isPicked ? '1.5px solid var(--accent)' : '1px solid var(--line)',
                        background: isPicked ? 'color-mix(in srgb, var(--accent) 6%, var(--bg))' : 'var(--bg)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                      }}
                    >
                      <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 12 }}>
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          <strong>{c.nickname || '网友'}</strong>
                          {isPicked && <Badge tone="info">当前回复目标</Badge>}
                          {c.ip_location && <span className="muted">· {c.ip_location}</span>}
                          <span className="muted">♡ {c.like_count}</span>
                        </div>
                        <span className="muted">{c.create_time ? fmtTime(c.create_time / 1000) : ''}</span>
                      </div>
                      <div style={{ fontSize: 13, color: 'var(--fg)', lineHeight: 1.5 }}>{c.content}</div>
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Button
                          size="sm"
                          kind="ghost"
                          busy={replyAiBusy && replyTargetId === c.id}
                          onClick={() => void handleAiDraftReply(c.content, c.id, c.nickname)}
                        >
                          ✨ AI 写回复
                        </Button>
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => {
                            setReplyTargetId(c.id)
                            setReplyTargetName(c.nickname || '网友')
                          }}
                        >
                          选为回复目标
                        </Button>
                        <Mono>{c.id.slice(0, 8)}</Mono>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </Card>
        </Stack>
      )}

      {/* 第 4 步：核验小红书账号并协议发评 */}
      {step === 'send' && (
        <Stack gap={12}>
          {(!commentNote || (!hasDraft && !lastSentOk)) && (
            <div
              className="hstack"
              style={{
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 8,
                padding: '9px 12px',
                borderRadius: 9,
                background: 'rgba(245,158,11,0.09)',
                border: '1px solid rgba(245,158,11,0.35)',
                fontSize: 12.5,
              }}
            >
              <span>
                ⚠️ 协议发评前尚缺少前置项：
                {[
                  !commentNote ? '未选定目标爆文' : '',
                  !hasDraft && !lastSentOk ? '尚未起草评论回复内容' : '',
                ]
                  .filter(Boolean)
                  .join('、')}
                。
              </span>
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                {!commentNote && (
                  <Button size="sm" kind="ghost" onClick={() => setStep(notes.length > 0 ? 'pick' : 'search')}>
                    {notes.length > 0 ? '去第 2 步选爆文' : '去第 1 步搜爆文'}
                  </Button>
                )}
                {commentNote && !hasDraft && !lastSentOk && (
                  <Button size="sm" kind="primary" onClick={() => setStep('draft')}>
                    去第 3 步起草回复 →
                  </Button>
                )}
              </div>
            </div>
          )}

          {commentsErr && <ErrorBox error={commentsErr} onClose={() => setCommentsErr(null)} />}

          {/* 账号核验卡 */}
          <Card
            title="🔐 小红书托管账号核验"
            subtitle="协议发送评论需要已绑定的小红书登录态 Cookie；未绑定时点击右侧一键前往绑定"
          >
            {activeAccount ? (
              <div
                className="hstack"
                style={{
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 10,
                  padding: '10px 12px',
                  borderRadius: 10,
                  background: 'rgba(16,185,129,0.08)',
                  border: '1px solid rgba(16,185,129,0.3)',
                  fontSize: 13,
                }}
              >
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <Badge tone="ok">✓ 账号已就绪</Badge>
                  <strong>{activeAccount.label || activeAccount.account_id}</strong>
                  <Mono>{activeAccount.account_id}</Mono>
                </div>
                <Button size="sm" kind="ghost" onClick={() => navigate('/user/accounts/xiaohongshu')}>
                  管理 / 切换小红书账号 →
                </Button>
              </div>
            ) : (
              <div
                className="hstack"
                style={{
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 10,
                  padding: '10px 12px',
                  borderRadius: 10,
                  background: 'rgba(245,158,11,0.1)',
                  border: '1px solid rgba(245,158,11,0.35)',
                  fontSize: 13,
                }}
              >
                <span>⚠️ 当前未绑定小红书托管账号，无法通过协议发表评论，请先完成账号绑定。</span>
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => navigate('/user/accounts/xiaohongshu')}
                >
                  前往绑定小红书账号 →
                </Button>
              </div>
            )}
          </Card>

          {/* 回复内容核对与协议发评 */}
          <Card
            title="🚀 预览回复正文并协议发评"
            subtitle="确认目标笔记、回复对象与文案无误后，调用 POST /api/platforms/xiaohongshu/protocol/comment 直发"
          >
            <Stack gap={12}>
              <div
                style={{
                  padding: '12px 14px',
                  borderRadius: 10,
                  background: 'var(--bg2)',
                  border: '1px solid var(--line)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 8,
                  fontSize: 13,
                }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                  <span>
                    <span className="muted">目标爆文：</span>
                    <strong>{commentNote ? (commentNote.title || commentNote.note_id) : '（未选定）'}</strong>
                  </span>
                  {commentNote && <Mono>{commentNote.note_id}</Mono>}
                </div>
                <div>
                  <span className="muted">发送类型：</span>
                  <Badge tone="info">
                    {replyTargetId ? `回复 @${replyTargetName}` : '一级公开评论'}
                  </Badge>
                </div>
                <div
                  style={{
                    padding: '10px 12px',
                    borderRadius: 8,
                    background: 'var(--bg)',
                    border: '1px solid var(--line)',
                    whiteSpace: 'pre-wrap',
                    lineHeight: 1.6,
                    color: hasDraft ? 'var(--fg)' : 'var(--fg3)',
                  }}
                >
                  {hasDraft ? replyDraft : '（尚未填写评论正文，请返回第 3 步输入或使用 AI 生成）'}
                </div>
              </div>

              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <Button size="sm" kind="ghost" onClick={() => setStep('draft')}>
                  ← 返回第 3 步修改回复
                </Button>
                <Button
                  size="sm"
                  kind="primary"
                  busy={sendBusy}
                  disabled={!canSend}
                  onClick={() => void handleSendComment()}
                >
                  🚀 协议发送评论
                </Button>
              </div>

              {lastSentOk && (
                <div
                  style={{
                    padding: '10px 12px',
                    borderRadius: 10,
                    background: 'rgba(16,185,129,0.1)',
                    border: '1px solid rgba(16,185,129,0.35)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div style={{ color: '#059669', fontSize: 13, fontWeight: 600 }}>
                    ✓ 协议评论已发送成功
                  </div>
                  {lastSentSummary && (
                    <div style={{ fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.5 }}>
                      {lastSentSummary}
                    </div>
                  )}
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Button size="sm" kind="ghost" onClick={() => setStep('draft')}>
                      返回第 3 步继续回复其他评论
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => setStep('pick')}>
                      返回第 2 步切换目标爆文
                    </Button>
                  </div>
                </div>
              )}
            </Stack>
          </Card>
        </Stack>
      )}

      <StepWizardFooter
        steps={steps}
        activeId={step}
        onChange={setStep}
        flowKey={XHS_DISCOVER_FLOW_KEY}
        mode={flowMode}
        pendingHint={pendingHint}
        readyHint={readyHint}
        finishAction={
          lastSentOk ? (
            <Button size="sm" kind="ghost" onClick={() => setStep('pick')}>
              ↻ 挑选下一篇爆文
            </Button>
          ) : undefined
        }
      />
    </Stack>
  )
}
