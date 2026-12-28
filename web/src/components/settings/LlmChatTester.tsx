import { useEffect, useRef, useState } from 'react'
import { api, useAction } from '../../api'
import { t, useLang } from '../../i18n'
import { Badge, Button, Field, Row, Textarea } from '../ui'

/** 裸对话测试：直接打 POST /api/llm/chat（多模型兜底），用于验证 key 链路。 */
export default function LlmChatTester() {
  const [lang] = useLang()
  const [text, setText] = useState(() => t('liveStd.k0001'))
  const prevDefaultRef = useRef(t('liveStd.k0001'))
  useEffect(() => {
    const nextDefault = t('liveStd.k0001')
    setText((curr) => (curr === prevDefaultRef.current ? nextDefault : curr))
    prevDefaultRef.current = nextDefault
  }, [lang])
  const [out, setOut] = useState<string | null>(null)
  const [meta, setMeta] = useState<{ model?: string; elapsed_ms?: number } | null>(null)

  const run = useAction(async () => {
    setOut(null)
    setMeta(null)
    const r = await api.post<{ content?: string; model?: string; elapsed_ms?: number }>(
      '/api/llm/chat',
      { messages: [{ role: 'user', content: text.trim() }], max_tokens: 200 },
    )
    setOut(r.content || t('chat.emptyResp'))
    setMeta({ model: r.model, elapsed_ms: r.elapsed_ms })
    return r
  })

  return (
    <Field label={t('chat.testLabel')} hint={t('chat.testHint')}>
      <Textarea value={text} onChange={setText} rows={2} />
      <Row gap={8}>
        <Button
          size="sm"
          kind="primary"
          busy={run.busy}
          disabled={!text.trim()}
          onClick={() => void run.run()}
        >
          {t('chat.send')}
        </Button>
        {meta?.model ? (
          <Badge tone="ok">
            {meta.model}
            {meta.elapsed_ms ? ` · ${Math.round(meta.elapsed_ms)}ms` : ''}
          </Badge>
        ) : null}
      </Row>
      {run.error ? (
        <div className="muted hint" style={{ marginTop: 6 }}>
          {t('chat.failPrefix')}
          {String(run.error).slice(0, 200)} {t('chat.failSuffix')}
        </div>
      ) : null}
      {out !== null ? (
        <div
          style={{
            marginTop: 6,
            padding: 8,
            border: '1px solid var(--border)',
            borderRadius: 6,
            whiteSpace: 'pre-wrap',
            fontSize: 12.5,
          }}
        >
          {out}
        </div>
      ) : null}
    </Field>
  )
}
