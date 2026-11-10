import { Badge, Card, Grid, Page, Stack, StatRow, StatTile, Table, type Tone } from '../components/ui'
import LiveCards from '../components/capability/LiveCards'
import { t , useLang } from '../i18n'
import {
  CAPS, CHANNELS, PITFALLS, SEND_HEADERS, SEND_QUERY, TASKS,
  type Status,
} from '../capability'

const TONE: Record<Status, Tone> = {
  done: 'ok',
  partial: 'warn',
  todo: 'neutral',
  blocked: 'bad',
}
const LABEL: Record<Status, string> = {
  done: t('cap.status.done'),
  partial: t('cap.status.partial'),
  todo: t('cap.status.todo'),
  blocked: t('cap.status.blocked'),
}

function Stat(props: { cap: (typeof CAPS)[number] }) {
  return (
    <StatTile
      label={<span className="clamp-1">{props.cap.name}</span>}
      value={<Badge tone={TONE[props.cap.status]}>{LABEL[props.cap.status]}</Badge>}
      hint={<span className="clamp-3">{props.cap.detail}</span>}
    />
  )
}

const DI: Record<string, string> = {
  send: t('cap.dir.send'),
  recv: t('cap.dir.recv'),
  both: t('cap.dir.both'),
}

export default function Capability() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const done = CAPS.filter((c) => c.status === 'done').length
  const partial = CAPS.filter((c) => c.status === 'partial').length
  const total = CAPS.length

  return (
    <Page title={t('cap.title')} desc={t('cap.desc')}>
      <Stack>
        <StatRow>
          <StatTile label={t('cap.stat.total')} value={total} />
          <StatTile
            label={t('cap.stat.done')}
            value={done}
            hint={t('cap.stat.done_hint')}
          />
          <StatTile
            label={t('cap.stat.partial')}
            value={partial}
            hint={t('cap.stat.partial_hint')}
          />
          <StatTile
            label={t('cap.stat.e2e')}
            value={<Badge tone="ok">{t('cap.stat.e2e_value')}</Badge>}
            hint={t('cap.stat.e2e_hint')}
          />
        </StatRow>

        <LiveCards />

        <Card title={t('cap.matrix.title')} subtitle={t('cap.matrix.subtitle')}>
          <Grid min={300}>
            {CAPS.map((c) => (
              <Stat key={c.name} cap={c} />
            ))}
          </Grid>
        </Card>

        <Card title={t('cap.channels.title')} subtitle={t('cap.channels.subtitle')}>
          <Table
            rows={CHANNELS}
            rowKey={(r) => r.host}
            columns={[
              { key: 'host', label: t('cap.col.host'), shrink: true, render: (r) => <code className="mono">{r.host}</code> },
              { key: 'kind', label: t('cap.col.endpoint'), shrink: true, render: (r) => <code className="mono">{r.kind}</code> },
              {
                key: 'dir',
                label: t('cap.col.direction'),
                shrink: true,
                width: 70,
                render: (r) => (
                  <Badge tone={r.dir === 'send' ? 'ok' : r.dir === 'recv' ? 'info' : 'neutral'}>
                    {DI[r.dir]}
                  </Badge>
                ),
              },
              { key: 'note', label: t('cap.col.note'), clip: 70 },
            ]}
          />
        </Card>

        <Card title={t('cap.send.title')} subtitle={t('cap.send.subtitle')}>
          <h3 className="sub">{t('cap.send.query_title')}</h3>
          <Table
            rows={SEND_QUERY}
            rowKey={(r) => r.key}
            columns={[
              { key: 'key', label: t('cap.col.param'), shrink: true, render: (r) => <code className="mono">{r.key}</code> },
              { key: 'sample', label: t('cap.col.sample'), shrink: true, render: (r) => <code className="mono">{r.sample}</code> },
              { key: 'note', label: t('cap.col.note'), clip: 60 },
            ]}
          />
          <h3 className="sub">{t('cap.send.headers_title')}</h3>
          <ul className="mono-list">
            {SEND_HEADERS.map((h) => (
              <li key={h}>
                <code className="mono">{h}</code>
              </li>
            ))}
          </ul>
          <p className="muted clamp-2">{t('cap.send.body_note')}</p>
        </Card>

        <Card title={t('cap.bogus.title')} subtitle={t('cap.bogus.subtitle')}>
          <p className="muted clamp-2">{t('cap.bogus.body')}</p>
          <div className="kvlist">
            <div className="kvitem">
              <span>
                <Badge tone="ok">{t('cap.badge.located')}</Badge>{' '}
                {t('cap.bogus.item_located')}
              </span>
            </div>
            <div className="kvitem">
              <span>
                <Badge tone="ok">{t('cap.badge.working')}</Badge>{' '}
                {t('cap.bogus.item_working')}
              </span>
            </div>
            <div className="kvitem">
              <span>
                <Badge tone="ok">{t('cap.badge.verified')}</Badge>{' '}
                {t('cap.bogus.item_verified')}
              </span>
            </div>
            <div className="kvitem">
              <span>
                <Badge tone="warn">{t('cap.badge.unverified')}</Badge>{' '}
                {t('cap.bogus.item_unverified')}
              </span>
            </div>
          </div>
        </Card>

        <Card title={t('cap.tasks.title')} subtitle={t('cap.tasks.subtitle')}>
          <Table
            rows={TASKS}
            rowKey={(r) => r.id}
            columns={[
              { key: 'id', label: '#', width: 52, shrink: true },
              {
                key: 'title',
                label: t('cap.col.task'),
                render: (r) => (
                  <div style={{ minWidth: 0 }}>
                    <div className="clamp-1">{r.title}</div>
                    <div className="muted hint clamp-2">{r.approach}</div>
                    <div className="muted hint clamp-1">
                      <code className="mono">{r.files}</code>
                    </div>
                  </div>
                ),
              },
              {
                key: 'status',
                label: t('cap.col.status'),
                width: 90,
                shrink: true,
                render: (r) => <Badge tone={TONE[r.status]}>{LABEL[r.status]}</Badge>,
              },
            ]}
          />
        </Card>

        <Card title={t('cap.pitfalls.title')} subtitle={t('cap.pitfalls.subtitle')}>
          <Table
            rows={PITFALLS}
            rowKey={(_, i) => String(i)}
            columns={[
              {
                key: 'wrong',
                label: t('cap.col.wrong'),
                clip: 60,
                render: (r) => <span className="strike clamp-2">{r.wrong}</span>,
              },
              { key: 'right', label: t('cap.col.right'), clip: 80, render: (r) => <span className="clamp-2">{r.right}</span> },
            ]}
          />
        </Card>
      </Stack>
    </Page>
  )
}