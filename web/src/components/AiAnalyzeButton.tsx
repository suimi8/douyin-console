// AI 分析入口 (design §2.8): 视频 / 图文 / 直播间三处共用。
//
// 三个入口的上下文与端点不同, 但下面这套约定必须完全一致, 所以收敛成一个组件:
//  - **只在显式点击后发请求** (useEffect 内禁止发起 ai/* 请求);
//  - 点击前把「本次将消耗一次模型调用」和「外发字段清单」(白名单 ≤8 项) 讲清楚;
//  - busy 去重 + 已等待秒数 (复用 lib/useWaitSeconds);
//  - 内联结果显示 + report_id + 「打开报告」;
//  - 失败可关闭, 字段清单始终保留 (让用户知道上一次究竟外发了什么);
//  - 缺上下文 / 未配置模型时置灰并给原因。
//
// 端点:
//  直播间   → POST /api/ai/analyze        {task:"live", room_id}
//  视频/图文 → POST /api/ai/analyze/custom {scope:"works", prompt, aweme_id}
//
// 白名单之外的任何字段都不会进 prompt: 直链原文、封面、music.play_url、cookie 一律不取。

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useAction, useQuery } from '../api'
import { t, useLang } from '../i18n'
import { useWaitSeconds } from '../lib/useWaitSeconds'
import { Markdown } from './Markdown'
import { llmSummary } from './ReportApi'
import { Button, ErrorBox, Row } from './ui'

export type AiAnalyzeScene = 'video' | 'image_text' | 'live'

export interface AiAnalyzeButtonProps {
  scene: AiAnalyzeScene
  /** 视频 / 图文的上下文锚: 缺失即置灰。 */
  awemeId?: string
  /** 直播间的上下文锚: 缺失即置灰。 */
  roomId?: string
  /** 白名单摘要 (只取 DIGEST_WHITELIST 里的键, 其余忽略)。 */
  digest?: Record<string, unknown>
}

/** 允许外发的字段 (design §2.8 白名单, 上限 8 项)。 */
const DIGEST_WHITELIST = [
  'aweme_id',
  'desc',
  'statistics',
  'statistics_meta',
  'duration',
  'author_nickname',
  'has_images',
  'has_play_url',
] as const

/** 字段清单硬上限, 与后端 AIRequestSummary.fields 约束一致。 */
const MAX_FIELDS = 8
/** desc 截断长度: 完整文案可能上千字, 没必要整段外发。 */
const MAX_DESC = 200
/** prompt 上限与后端一致 (4000 字), 超了后端直接 400。 */
const MAX_PROMPT = 4000
/** 分析可能跑几十秒, 默认 20s 请求超时会误判成后端假死。 */
const ANALYZE_TIMEOUT_MS = 180000

interface LlmProvidersResp {
  chain?: unknown[]
  providers?: unknown[]
  stats?: { chain_length?: number; providers?: number }
}

/** POST /api/ai/analyze 与 /api/ai/analyze/custom 的共同返回面。 */
interface AiAnalyzeResult {
  rendered?: string | null
  text?: string | null
  report_id?: string | null
  model?: string | null
  injection_flags?: string[]
  from_cache?: boolean
  elapsed_ms?: number | null
  [k: string]: unknown
}

/** 只保留白名单内的键, 并按 agents 约定把 desc 截断。 */
function pickDigest(src: Record<string, unknown> | undefined): {
  fields: string[]
  values: Record<string, unknown>
} {
  const values: Record<string, unknown> = {}
  const fields: string[] = []
  for (const key of DIGEST_WHITELIST) {
    if (fields.length >= MAX_FIELDS) break
    const v = src?.[key]
    if (v === undefined || v === null || v === '') continue
    values[key] = key === 'desc' ? String(v).slice(0, MAX_DESC) : v
    fields.push(key)
  }
  return { fields, values }
}

/** 把摘要值写成 prompt 里的一行; 对象走 JSON, 不引入任何格式化依赖。 */
function formatValue(v: unknown): string {
  if (typeof v === 'string') return v
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  if (v === null) return 'null'
  const s = JSON.stringify(v)
  return typeof s === 'string' ? s : String(v)
}

/** 组装自由 prompt: 只含 aweme_id + 白名单摘要, 末行约束「不要编造」。 */
function buildPrompt(scene: AiAnalyzeScene, awemeId: string, values: Record<string, unknown>): string {
  const lines = [
    scene === 'image_text'
      ? '请分析这条图文作品的表现，并给出可执行的改进建议。'
      : '请分析这条视频作品的表现，并给出可执行的改进建议。',
    '',
    `aweme_id: ${awemeId}`,
  ]
  for (const [k, v] of Object.entries(values)) {
    if (k === 'aweme_id') continue
    lines.push(`${k}: ${formatValue(v)}`)
  }
  lines.push('', '只依据上面给出的字段作答；字段缺失就说「数据未提供」，不要编造。')
  return lines.join('\n').slice(0, MAX_PROMPT)
}

export default function AiAnalyzeButton(props: AiAnalyzeButtonProps) {
  useLang()
  const isLive = props.scene === 'live'
  const awemeId = (props.awemeId ?? '').trim()
  const roomId = (props.roomId ?? '').trim()
  const contextId = isLive ? roomId : awemeId
  const ctxField = isLive ? 'room_id' : 'aweme_id'

  const { fields, values } = useMemo(() => pickDigest(props.digest), [props.digest])

  // LLM 就绪状态只能从 registry 的 chain_preview 拿 (/api/llm/providers 非 ai/* 端点)。
  const llmQ = useQuery(() => api.get<LlmProvidersResp>('/api/llm/providers'), [])
  const llm = useMemo(() => llmSummary(llmQ.data, llmQ.error), [llmQ.data, llmQ.error])

  const analyze = useAction(async () => {
    if (isLive) {
      return api.post<AiAnalyzeResult>(
        '/api/ai/analyze',
        {
          task: 'live',
          room_id: contextId,
          minutes: 1440,
          output_format: 'markdown',
          persist: true,
        },
        undefined,
        ANALYZE_TIMEOUT_MS,
      )
    }
    return api.post<AiAnalyzeResult>(
      '/api/ai/analyze/custom',
      {
        scope: 'works',
        prompt: buildPrompt(props.scene, awemeId, values),
        aweme_id: awemeId,
        minutes: 1440,
        persist: true,
      },
      undefined,
      ANALYZE_TIMEOUT_MS,
    )
  })

  const waited = useWaitSeconds(analyze.busy)
  const [closed, setClosed] = useState(false)

  // 切换作品/房间时必须丢弃上一次的内联结果 (keep-alive 页面不会重新挂载组件)。
  // 这里只清本地状态, 不触发任何请求。
  useEffect(() => {
    analyze.clear()
    setClosed(false)
  }, [contextId, analyze.clear])

  const clearAll = useCallback(() => {
    analyze.clear()
    setClosed(false)
  }, [analyze.clear])

  // 只有「确认无可用模型」才置灰; /api/llm/providers 失败 (如 401) 时不拦,
  // 让用户点下去拿到真实的鉴权/网络错误, 而不是被误报成「未配置」。
  const noLlm = !llmQ.loading && !llmQ.error && !llm.ready
  const disabledReason = !contextId
    ? t('ai.disabled.no_context', { field: ctxField })
    : noLlm
      ? t('ai.err.not_configured')
      : ''
  const disabled = !!disabledReason

  const label = isLive
    ? t('ai.btn.analyze_live')
    : props.scene === 'image_text'
      ? t('ai.btn.analyze_image')
      : t('ai.btn.analyze')

  const res = analyze.result
  const content = res
    ? (typeof res.rendered === 'string' && res.rendered.trim()
        ? res.rendered
        : typeof res.text === 'string'
          ? res.text
          : '')
    : ''
  const flags = res?.injection_flags ?? []

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 5, minWidth: 0 }}>
      <Row gap={8}>
        <Button
          size="sm"
          kind="ghost"
          busy={analyze.busy}
          disabled={disabled}
          title={disabledReason || t('ai.hint.cost')}
          onClick={() => {
            // busy 去重: 连点时不再排队第二次调用。
            if (analyze.busy || disabled) return
            setClosed(false)
            void analyze.run()
          }}
        >
          {analyze.busy ? t('ai.busy.waiting', { n: waited }) : label}
        </Button>
        <span className="muted hint">{t('ai.hint.cost')}</span>
      </Row>

      {disabled ? <div className="hint" style={{ color: 'var(--bad)' }}>{disabledReason}</div> : null}

      {fields.length ? (
        <div className="muted hint" style={{ maxWidth: 560 }}>
          {t('ai.fields.sent', { fields: fields.join(', ') })} ·{' '}
          {t('ai.fields.count', { n: fields.length })}
        </div>
      ) : null}

      {analyze.error && !closed ? (
        <div style={{ maxWidth: 560, width: '100%' }}>
          <ErrorBox error={analyze.error} onRetry={clearAll} onClose={clearAll} />
        </div>
      ) : null}

      {res ? (
        <div
          style={{
            maxWidth: 640,
            width: '100%',
            border: '1px solid var(--line)',
            borderRadius: 'var(--radius)',
            padding: 10,
          }}
        >
          <div className="muted hint" style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <span>
              {t('ai.report.id')}: <code className="mono">{res.report_id || '—'}</code>
            </span>
            {typeof res.model === 'string' && res.model ? <span>· {res.model}</span> : null}
            {typeof res.elapsed_ms === 'number' ? <span>· {res.elapsed_ms} ms</span> : null}
          </div>
          {res.report_id ? (
            <div style={{ marginTop: 6 }}>
              <Link className="btn btn-ghost btn-sm" to="/ai">
                {t('ai.report.open')}
              </Link>
            </div>
          ) : null}
          {flags.length ? (
            <div className="hint" style={{ color: 'var(--warn)', marginTop: 6 }}>
              {t('ai.custom.injection', { n: flags.length })}
            </div>
          ) : null}
          <div style={{ marginTop: 8 }}>
            {content ? (
              <Markdown text={content} />
            ) : (
              <div className="muted hint">{t('ai.err.empty')}</div>
            )}
          </div>
        </div>
      ) : null}
    </div>
  )
}