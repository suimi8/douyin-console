// 小红书全协议「爆文搜索 · 热点发现 · 评论区 AI 互动」工作台页签。
// 复用后端 XYS_ + mnsv2 签名协议，支持：
//   1. 站内关键词搜爆文（综合/最热/最新、图文/视频筛选）；
//   2. 频道热门发现流（推荐/穿搭/美食/彩妆/家居/职场/旅行/健身）；
//   3. 一键将任意爆文送入「笔记版式」拆解仿写；
//   4. 协议拉取任意笔记评论区 + AI 生成高情商回复 + 协议直接发送评论/回复。

import { useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api, localizeApiError } from '../api'
import { t, useLang } from '../i18n'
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

function getStepSubtitle(s: XhsDiscoverStep): string {
  if (s === 'search') return t('pubHub.disc.sub.search')
  if (s === 'pick') return t('pubHub.disc.sub.pick')
  if (s === 'draft') return t('pubHub.disc.sub.draft')
  return t('pubHub.disc.sub.send')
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

const DEFAULT_CAT = '\u63a8\u8350'
function getCategories() {
  return [
    { value: '\u63a8\u8350', label: t('pubHub.disc.cat.recommend') },
    { value: '\u7a7f\u642d', label: t('pubHub.disc.cat.fashion') },
    { value: '\u7f8e\u98df', label: t('pubHub.disc.cat.food') },
    { value: '\u5f69\u5986', label: t('pubHub.disc.cat.beauty') },
    { value: '\u5bb6\u5c45', label: t('pubHub.disc.cat.home') },
    { value: '\u804c\u573a', label: t('pubHub.disc.cat.career') },
    { value: '\u60c5\u611f', label: t('pubHub.disc.cat.love') },
    { value: '\u5f71\u89c6', label: t('pubHub.disc.cat.movie') },
    { value: '\u65c5\u884c', label: t('pubHub.disc.cat.travel') },
    { value: '\u5065\u8eab', label: t('pubHub.disc.cat.fitness') },
    { value: '\u6e38\u620f', label: t('pubHub.disc.cat.gaming') },
  ]
}

function getSortOptions() {
  return [
    { value: 'general', label: t('pubHub.disc.sort.general') },
    { value: 'popularity_descending', label: t('pubHub.disc.sort.hot') },
    { value: 'time_descending', label: t('pubHub.disc.sort.latest') },
  ]
}

function getTypeOptions() {
  return [
    { value: '0', label: t('pubHub.disc.type.all') },
    { value: '2', label: t('pubHub.disc.type.image') },
    { value: '1', label: t('pubHub.disc.type.video') },
  ]
}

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
  const [lang] = useLang()
  const categories = getCategories()
  const sortOptions = getSortOptions()
  const typeOptions = getTypeOptions()
  const navigate = useNavigate()
  const { accounts, activeAccountId } = useAccount()
  const activeAccount =
    accounts.find((a) => a.account_id === activeAccountId) ?? accounts[0] ?? null

  const [flowMode, setFlowMode] = useStepFlowMode(XHS_DISCOVER_FLOW_KEY, 'sequential')
  const [step, setStep] = useState<XhsDiscoverStep>('search')

  const [keyword, setKeyword] = useState('')
  const [sort, setSort] = useState('popularity_descending')
  const [noteType, setNoteType] = useState('0')
  const [category, setCategory] = useState(DEFAULT_CAT)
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
        throw new Error(localizeApiError(r.error || r.hint || t('pubHub.disc.searchEmpty')))
      }
      const list = Array.isArray(r.notes) ? r.notes : []
      setNotes(list)
      setListLabel(t('pubHub.disc.searchLabel', { kw }))
      toast.success(t('pubHub.disc.searchHit', { n: list.length }))
      if (list.length > 0) {
        setStep('pick')
      }
    } catch (ex) {
      setErr(toErr(ex, t('pubHub.disc.searchFailed')))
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
      if (!r.ok) throw new Error(r.error || t('pubHub.disc.feedFailed'))
      const list = Array.isArray(r.notes) ? r.notes : []
      setNotes(list)
      setListLabel(t('pubHub.disc.feedLabel', { cat: categories.find((c) => c.value === cat)?.label || cat }))
      if (list.length > 0) {
        setStep('pick')
      }
    } catch (ex) {
      setErr(toErr(ex, t('pubHub.disc.feedFailed')))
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
      if (!r.ok) throw new Error(r.error || t('pubHub.disc.commentsFailed'))
      setComments(Array.isArray(r.comments) ? r.comments : [])
    } catch (ex) {
      setCommentsErr(toErr(ex, t('pubHub.disc.collectCommentsFailed')))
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
      setReplyTargetName(authorName || t('pubHub.disc.thisComment'))
    }
    setReplyAiBusy(true)
    try {
      const r = await api.post<{ ok: boolean; reply?: string }>(
        '/api/platforms/xiaohongshu/studio/comment_reply',
        {
          note_title: commentNote?.title || '',
          comment_text: commentText,
          tone: t('pubHub.disc.toneWarm'),
        },
        undefined,
        45000,
      )
      if (r.reply) {
        setReplyDraft(r.reply)
        setLastSentOk(false)
      }
    } catch (ex) {
      toast.error(ex instanceof Error ? ex.message : t('pubHub.disc.aiReplyFailed'))
    } finally {
      setReplyAiBusy(false)
    }
  }

  const handleSendComment = async () => {
    if (!commentNote) {
      toast.warn(t('pubHub.disc.needTargetNote'))
      return
    }
    const txt = replyDraft.trim()
    if (!txt) {
      toast.warn(t('pubHub.disc.needReplyBody'))
      return
    }
    if (!activeAccount) {
      toast.warn(t('pubHub.disc.needXhsAccount'))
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
        toast.success(localizeApiError(r.detail) || t('pubHub.disc.sendOk'))
        const targetInfo = replyTargetId ? t('pubHub.disc.replyToUser', { name: replyTargetName }) : t('pubHub.disc.topCommentAction')
        setLastSentOk(true)
        setLastSentSummary(
          t('pubHub.disc.sentSummary', { acct: activeAccount.label || activeAccount.account_id, note: commentNote.title || commentNote.note_id, target: targetInfo, body: `${txt.slice(0, 60)}${txt.length > 60 ? '…' : ''}` }),
        )
        setReplyDraft('')
        setReplyTargetId('')
        setReplyTargetName('')
        void fetchComments(commentNote)
      } else {
        toast.warn(localizeApiError(r.detail) || t('pubHub.disc.sendNotOk'))
      }
    } catch (ex) {
      setCommentsErr(toErr(ex, t('pubHub.disc.sendFailed')))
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
        title: t('pubHub.disc.step1Title'),
        desc: notes.length > 0 ? t('pubHub.disc.step1DescDone', { n: notes.length }) : t('pubHub.disc.step1DescIdle'),
        done: notes.length > 0,
        unlocked: true,
        badge: notes.length > 0 ? t('pubHub.disc.notesCount', { n: notes.length }) : t('pubHub.disc.pendingSearch'),
      },
      {
        id: 'pick',
        title: t('pubHub.disc.step2Title'),
        desc: commentNote
          ? t('pubHub.disc.step2DescTarget', { title: (commentNote.title || commentNote.note_id).slice(0, 14) })
          : adoptedNoteId
            ? t('pubHub.disc.step2DescAdopted')
            : t('pubHub.disc.step2DescIdle'),
        done: Boolean(commentNote || adoptedNoteId),
        unlocked: notes.length > 0,
        lockReason: t('pubHub.disc.step1First'),
        badge: commentNote ? t('pubHub.disc.badgeTarget') : adoptedNoteId ? t('pubHub.disc.badgeAdopted') : notes.length > 0 ? t('pubHub.disc.badgePick') : t('pubHub.wiz.pendingPrereq'),
      },
      {
        id: 'draft',
        title: t('pubHub.disc.step3Title'),
        desc: hasDraft
          ? t('pubHub.disc.step3DescDraft', { n: replyDraft.trim().length })
          : commentNote
            ? t('pubHub.disc.step3DescComments', { n: comments.length })
            : t('pubHub.disc.step3DescIdle'),
        done: hasDraft,
        unlocked: Boolean(commentNote),
        lockReason: t('pubHub.disc.step2First'),
        badge: hasDraft ? t('pubHub.cover.charsBadge', { n: replyDraft.trim().length }) : comments.length > 0 ? t('pubHub.disc.commentsCount', { n: comments.length }) : t('pubHub.disc.badgeDraft'),
      },
      {
        id: 'send',
        title: t('pubHub.disc.step4Title'),
        desc: lastSentOk
          ? t('pubHub.disc.step4DescSent')
          : activeAccount
            ? t('pubHub.disc.step4DescAcct', { acct: activeAccount.label || activeAccount.account_id })
            : t('pubHub.disc.step4DescNoAcct'),
        done: Boolean(lastSentOk),
        unlocked: Boolean((commentNote && hasDraft) || lastSentOk),
        lockReason: !commentNote
          ? t('pubHub.disc.lockStep2')
          : t('pubHub.disc.lockStep3'),
        badge: lastSentOk ? t('pubHub.disc.badgeSent') : activeAccount ? t('pubHub.disc.badgeAcctReady') : t('pubHub.disc.badgeNoAcct'),
      },
    ],
    [notes.length, commentNote, adoptedNoteId, hasDraft, replyDraft, comments.length, lastSentOk, activeAccount, lang],
  )

  const activeIdx = Math.max(0, steps.findIndex((s) => s.id === step))
  const curStep = steps[activeIdx] ?? steps[0]

  const pendingHint =
    step === 'search'
      ? t('pubHub.disc.pendSearch')
      : step === 'pick'
        ? t('pubHub.disc.pendPick')
        : step === 'draft'
          ? !commentNote
            ? t('pubHub.disc.pendDraftNoNote')
            : t('pubHub.disc.pendDraft')
          : !activeAccount
            ? t('pubHub.disc.pendSendNoAcct')
            : !canSend
              ? t('pubHub.disc.pendSendIncomplete')
              : t('pubHub.disc.pendSendReady')

  const readyHint =
    step === 'search'
      ? t('pubHub.disc.readySearch', { n: notes.length })
      : step === 'pick'
        ? commentNote
          ? t('pubHub.disc.readyPickTarget')
          : t('pubHub.disc.readyPickAdopted')
        : step === 'draft'
          ? t('pubHub.disc.readyDraft')
          : t('pubHub.disc.readySent')

  const commentCoverUrl = commentNote ? safeHttpUrl(commentNote.cover) : ''
  const commentLinkUrl = commentNote ? safeHttpUrl(commentNote.url) : ''

  return (
    <Stack gap={14}>
      <StepWizardBar
        title={t('pubHub.disc.wizTitle')}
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
        subtitle={getStepSubtitle(step)}
        actions={
          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
            <Badge tone={activeAccount ? 'ok' : 'warn'}>
              {activeAccount
                ? t('pubHub.disc.xhsAcctBadge', { acct: activeAccount.label || activeAccount.account_id })
                : t('pubHub.disc.noXhsAcctBadge')}
            </Badge>
            {!activeAccount && (
              <Button
                size="sm"
                kind="primary"
                onClick={() => navigate('/user/accounts/xiaohongshu')}
              >
                {t('pubHub.disc.goBindAcct')}
              </Button>
            )}
          </div>
        }
      />

      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      {/* 第 1 步：检索爆文或浏览频道 */}
      {step === 'search' && (
        <Card
          title={t('pubHub.disc.searchCardTitle')}
          subtitle={t('pubHub.disc.searchCardSub')}
          actions={
            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <Badge tone={activeAccount ? 'ok' : 'warn'}>
                {activeAccount
                  ? t('pubHub.disc.boundBadge', { acct: activeAccount.label || activeAccount.account_id })
                  : t('pubHub.disc.unboundLimited')}
              </Badge>
              {!activeAccount && (
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={() => navigate('/user/accounts/xiaohongshu')}
                >
                  {t('pubHub.disc.bindXhsBtn')}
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
                    placeholder={t('pubHub.disc.searchPh')}
                    disabled={busy}
                  />
                </div>
                <div style={{ width: 170 }}>
                  <Select value={sort} onChange={setSort} options={sortOptions} disabled={busy} />
                </div>
                <div style={{ width: 130 }}>
                  <Select value={noteType} onChange={setNoteType} options={typeOptions} disabled={busy} />
                </div>
                <Button type="submit" size="sm" kind="primary" busy={busy} disabled={!keyword.trim()}>
                  {t('pubHub.disc.searchBtn')}
                </Button>
              </div>
            </form>

            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <span className="muted" style={{ fontSize: 12 }}>{t('pubHub.disc.channelLabel')}</span>
              {categories.map((cat) => (
                <Button
                  key={cat.value}
                  size="sm"
                  kind={category === cat.value && listLabel.includes(cat.label) ? 'primary' : 'ghost'}
                  busy={feedBusy && category === cat.value}
                  onClick={() => void handleLoadFeed(cat.value)}
                >
                  {cat.label}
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
                  {t('pubHub.disc.readyPrefix')}<strong>{listLabel || t('pubHub.disc.viralList')}</strong>{t('pubHub.disc.notesTotalSuffix', { n: notes.length })}
                </span>
                <Button size="sm" kind="primary" onClick={() => setStep('pick')}>
                  {t('pubHub.disc.goStep2Btn')}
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
              <span>{t('pubHub.disc.warnNoNotes')}</span>
              <Button size="sm" kind="primary" onClick={() => setStep('search')}>
                {t('pubHub.disc.goStep1Search')}
              </Button>
            </div>
          )}

          <Card
            title={listLabel ? t('pubHub.disc.listTitleCount', { label: listLabel, n: notes.length }) : t('pubHub.disc.listDefaultTitle')}
            subtitle={t('pubHub.disc.listSub')}
            actions={
              <Button size="sm" kind="ghost" onClick={() => setStep('search')}>
                {t('pubHub.disc.reSearchBtn')}
              </Button>
            }
          >
            {notes.length === 0 ? (
              <Empty
                label={t('pubHub.disc.emptyNotes')}
                hint={t('pubHub.disc.emptyNotesHint')}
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
                            alt={n.title || t('pubHub.disc.coverAlt')}
                            referrerPolicy="no-referrer"
                            style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                          />
                        ) : (
                          <div className="muted" style={{ padding: 20, textAlign: 'center', fontSize: 12 }}>{t('pubHub.disc.noCover')}</div>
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
                            {isSelectedComment ? t('pubHub.disc.tagSelected') : t('pubHub.disc.tagAdopted')}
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
                          {n.title || t('pubHub.disc.untitledNote')}
                        </div>
                        <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 11.5 }}>
                          <span className="muted clamp-1">{n.author?.name || t('pubHub.disc.xhsCreator')}</span>
                          <Badge tone="neutral">{n.type === 'video' ? t('pubHub.disc.typeVideoShort') : t('pubHub.disc.typeImageShort')}</Badge>
                        </div>
                        <div className="hstack" style={{ gap: 6, marginTop: 'auto', paddingTop: 6, flexWrap: 'wrap' }}>
                          <Button size="sm" kind="primary" onClick={() => handleAdopt(n)}>
                            {t('pubHub.disc.adoptBtn')}
                          </Button>
                          <Button size="sm" onClick={() => void openComments(n)}>
                            {t('pubHub.disc.engageBtn')}
                          </Button>
                          {linkUrl && (
                            <a
                              href={linkUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="btn btn-ghost btn-sm"
                            >
                              {t('pubHub.disc.origPost')}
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
              <span>{t('pubHub.disc.warnNoTarget')}</span>
              <div className="hstack" style={{ gap: 6 }}>
                {notes.length === 0 && (
                  <Button size="sm" kind="ghost" onClick={() => setStep('search')}>
                    {t('pubHub.disc.goStep1Short')}
                  </Button>
                )}
                <Button size="sm" kind="primary" onClick={() => setStep(notes.length > 0 ? 'pick' : 'search')}>
                  {notes.length > 0 ? t('pubHub.disc.goStep2Pick') : t('pubHub.disc.goSearchFirst')}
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
                    alt={commentNote.title || t('pubHub.disc.coverAlt')}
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
                    {commentNote.title || t('pubHub.disc.untitledNote')}
                  </div>
                  <div className="hstack muted" style={{ gap: 8, fontSize: 12, flexWrap: 'wrap', marginTop: 3 }}>
                    <span>{t('pubHub.disc.creatorLabel')}{commentNote.author?.name || t('pubHub.disc.xhsCreator')}</span>
                    <span>❤️ {commentNote.liked_count || '0'}</span>
                    <Mono>{commentNote.note_id}</Mono>
                  </div>
                </div>
              </div>
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" busy={commentsBusy} onClick={() => void fetchComments(commentNote)}>
                  {t('pubHub.disc.refreshComments')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => setStep('pick')}>
                  {t('pubHub.disc.changeTarget')}
                </Button>
                {commentLinkUrl && (
                  <a
                    href={commentLinkUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="btn btn-ghost btn-sm"
                  >
                    {t('pubHub.disc.origPost')}
                  </a>
                )}
              </div>
            </div>
          )}

          {/* 回复草稿起草区 */}
          <Card
            title={t('pubHub.disc.draftCardTitle')}
            subtitle={t('pubHub.disc.draftCardSub')}
          >
            <Stack gap={10}>
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12.5 }}>
                <span>
                  {replyTargetId ? (
                    <>{t('pubHub.disc.replyingPrefix')}<strong>@{replyTargetName}</strong>{t('pubHub.disc.subReplySuffix')}</>
                  ) : (
                    <>{t('pubHub.disc.postModePrefix')}<strong>{t('pubHub.disc.topComment')}</strong></>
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
                    {t('pubHub.disc.switchToTop')}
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
                placeholder={t('pubHub.disc.replyPh')}
                disabled={sendBusy}
              />

              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <span className="muted" style={{ fontSize: 12 }}>
                  {t('pubHub.disc.charCount', { n: replyDraft.trim().length })}
                </span>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    busy={replyAiBusy}
                    disabled={!commentNote}
                    onClick={() => void handleAiDraftReply(commentNote?.title || t('pubHub.disc.greatShare'))}
                  >
                    {t('pubHub.disc.aiGenComment')}
                  </Button>
                  <Button
                    size="sm"
                    kind="primary"
                    disabled={!commentNote || !hasDraft}
                    onClick={() => setStep('send')}
                  >
                    {t('pubHub.disc.goStep4Btn')}
                  </Button>
                </div>
              </div>
            </Stack>
          </Card>

          {/* 采集到的评论列表 */}
          <Card
            title={t('pubHub.disc.commentsTitle', { n: comments.length })}
            subtitle={t('pubHub.disc.commentsSub')}
          >
            {commentsBusy ? (
              <div className="muted" style={{ textAlign: 'center', padding: 20 }}>{t('pubHub.disc.fetchingComments')}</div>
            ) : comments.length === 0 ? (
              <Empty
                label={commentNote ? t('pubHub.disc.noComments') : t('pubHub.disc.pickNoteFirstComments')}
                hint={t('pubHub.disc.commentsLoginHint')}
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
                          <strong>{c.nickname || t('pubHub.disc.netizen')}</strong>
                          {isPicked && <Badge tone="info">{t('pubHub.disc.currentTargetBadge')}</Badge>}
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
                          {t('pubHub.disc.aiWriteReply')}
                        </Button>
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => {
                            setReplyTargetId(c.id)
                            setReplyTargetName(c.nickname || t('pubHub.disc.netizen'))
                          }}
                        >
                          {t('pubHub.disc.pickAsTarget')}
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
                {t('pubHub.disc.missingBeforeSend', { items: [!commentNote ? t('pubHub.disc.missingTarget') : '', !hasDraft && !lastSentOk ? t('pubHub.disc.missingDraft') : ''].filter(Boolean).join(', ') })}
              </span>
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                {!commentNote && (
                  <Button size="sm" kind="ghost" onClick={() => setStep(notes.length > 0 ? 'pick' : 'search')}>
                    {notes.length > 0 ? t('pubHub.disc.goStep2Short') : t('pubHub.disc.goStep1Short2')}
                  </Button>
                )}
                {commentNote && !hasDraft && !lastSentOk && (
                  <Button size="sm" kind="primary" onClick={() => setStep('draft')}>
                    {t('pubHub.disc.goStep3Draft')}
                  </Button>
                )}
              </div>
            </div>
          )}

          {commentsErr && <ErrorBox error={commentsErr} onClose={() => setCommentsErr(null)} />}

          {/* 账号核验卡 */}
          <Card
            title={t('pubHub.disc.verifyCardTitle')}
            subtitle={t('pubHub.disc.verifyCardSub')}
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
                  <Badge tone="ok">{t('pubHub.gen.acctReadyBadge')}</Badge>
                  <strong>{activeAccount.label || activeAccount.account_id}</strong>
                  <Mono>{activeAccount.account_id}</Mono>
                </div>
                <Button size="sm" kind="ghost" onClick={() => navigate('/user/accounts/xiaohongshu')}>
                  {t('pubHub.disc.manageXhsAcct')}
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
                <span>{t('pubHub.disc.noAcctWarn')}</span>
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => navigate('/user/accounts/xiaohongshu')}
                >
                  {t('pubHub.disc.goBindXhs')}
                </Button>
              </div>
            )}
          </Card>

          {/* 回复内容核对与协议发评 */}
          <Card
            title={t('pubHub.disc.previewCardTitle')}
            subtitle={t('pubHub.disc.previewCardSub')}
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
                    <span className="muted">{t('pubHub.disc.targetNoteRow')}</span>
                    <strong>{commentNote ? (commentNote.title || commentNote.note_id) : t('pubHub.disc.notSelected')}</strong>
                  </span>
                  {commentNote && <Mono>{commentNote.note_id}</Mono>}
                </div>
                <div>
                  <span className="muted">{t('pubHub.disc.sendTypeRow')}</span>
                  <Badge tone="info">
                    {replyTargetId ? t('pubHub.disc.replyToUser', { name: replyTargetName }) : t('pubHub.disc.topComment')}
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
                  {hasDraft ? replyDraft : t('pubHub.disc.emptyDraftPreview')}
                </div>
              </div>

              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <Button size="sm" kind="ghost" onClick={() => setStep('draft')}>
                  {t('pubHub.disc.backStep3Edit')}
                </Button>
                <Button
                  size="sm"
                  kind="primary"
                  busy={sendBusy}
                  disabled={!canSend}
                  onClick={() => void handleSendComment()}
                >
                  {t('pubHub.disc.sendCommentBtn')}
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
                    {t('pubHub.disc.sentBanner')}
                  </div>
                  {lastSentSummary && (
                    <div style={{ fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.5 }}>
                      {lastSentSummary}
                    </div>
                  )}
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Button size="sm" kind="ghost" onClick={() => setStep('draft')}>
                      {t('pubHub.disc.backStep3More')}
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => setStep('pick')}>
                      {t('pubHub.disc.backStep2Switch')}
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
              {t('pubHub.disc.pickNextBtn')}
            </Button>
          ) : undefined
        }
      />
    </Stack>
  )
}
