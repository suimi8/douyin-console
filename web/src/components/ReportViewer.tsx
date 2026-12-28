import { useState } from 'react'
import { t, useLang } from '../i18n'
import {
  Async,
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  Row,
  Tabs,
  fmtTime,
} from './ui'
import { Markdown, PlainText, SafeHtml } from './Markdown'
import type { ReportDetail } from './ReportApi'
import {
  downloadFile,
  fmtLabel,
  fmtMs,
  taskLabel,
  prettyPayload,
  reportExt,
  reportMime,
} from './ReportApi'

/**
 * 按 output_format 选渲染器。
 * AI 报告是"不可信外部数据的二次加工", 这里只允许走 Markdown.tsx 的三条消毒通道,
 * 任何分支都不许自己拼 dangerouslySetInnerHTML。
 */
function Rendered(props: { detail: ReportDetail }) {
  const { output_format, rendered } = props.detail
  const text = rendered ?? ''
  if (!text.trim()) return <Empty label={t('rv.noBody')} hint={t('rv.noBodyHint')} />
  if (output_format === 'html') return <SafeHtml html={text} />
  if (output_format === 'text') return <PlainText text={text} />
  return <Markdown text={text} />
}

export default function ReportViewer(props: {
  detail: ReportDetail | null
  loading: boolean
  error: unknown
  onRetry: () => void
  onDelete: (d: ReportDetail) => void
}) {
  useLang()
  const [tab, setTab] = useState('content')

  if (!props.detail && !props.loading && !props.error) {
    return (
      <Card title={t('rv.title')}>
        <Empty label={t('rv.pickHint')} hint={t('rv.pickHint2')} />
      </Card>
    )
  }

  const d = props.detail
  const fmt = d?.output_format ?? 'markdown'
  const body = (d?.rendered ?? '')
  const payload = d ? prettyPayload(d.payload) : ''

  return (
    <Card
      title={d ? `${t('rv.title')} · ${taskLabel(d.task ?? '')}` : t('rv.title')}
      subtitle={d?.id}
      actions={
        d ? (
          <Row gap={6}>
            <CopyButton text={body} label={t('rv.copyAll')} />
            <Button
              size="sm"
              onClick={() =>
                downloadFile(`${d.id}.${reportExt(fmt)}`, reportMime(fmt), body || '')
              }
              disabled={!body}
              title={t('rv.downloadTitle', { ext: reportExt(fmt) })}
            >
              {t('rv.export')} .{reportExt(fmt)}
            </Button>
            <Button size="sm" kind="danger" onClick={() => props.onDelete(d)}>
              {t('common.delete')}
            </Button>
          </Row>
        ) : undefined
      }
    >
      <Async
        loading={props.loading}
        error={props.error}
        data={d}
        onRetry={props.onRetry}
      >
        {(detail) => (
          <>
            <div style={{ marginBottom: 6 }}>
              <Row gap={6}>
                <Badge tone="ok">{taskLabel(detail.task ?? '')}</Badge>
                <Badge tone="info">
                  {fmtLabel(detail.output_format ?? '')}
                </Badge>
                <span className="muted hint">{t('rv.model')} {detail.model || '—'}</span>
                {detail.provider ? <span className="muted hint">· {detail.provider}</span> : null}
              </Row>
            </div>
            <div className="muted hint" style={{ marginBottom: 10 }}>
              <Row gap={12}>
                <span>{t('rv.created')} {fmtTime(detail.created_at)}</span>
                <span>{t('rv.elapsed')} {fmtMs(detail.elapsed_ms)}</span>
                {detail.room_id ? <span>{t('rv.roomId')} {detail.room_id}</span> : null}
                {detail.account_id ? <span>{t('rv.accountId')} {detail.account_id}</span> : null}
              </Row>
            </div>

            <Tabs
              active={tab}
              onChange={setTab}
              tabs={[
                { key: 'content', label: t('rv.body') },
                { key: 'payload', label: t('rv.payload'), count: payload ? 1 : 0 },
              ]}
            />

            {tab === 'payload' ? (
              payload ? (
                <div className="scroll" style={{ maxHeight: 640 }}>
                  <PlainText text={payload} />
                </div>
              ) : (
                <Empty label={t('rv.noPayload')} hint={t('rv.noPayloadHint')} />
              )
            ) : (
              <div className="scroll" style={{ maxHeight: 640 }}>
                <Rendered detail={detail} />
              </div>
            )}
          </>
        )}
      </Async>
    </Card>
  )
}