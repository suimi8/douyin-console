import { useState } from 'react'
import { api, useAction } from '../api'
import { t } from '../i18n'
import { Button, ErrorBox, Field, Input, Modal, Textarea } from './ui'

/** 在插件市场目录生成最小插件骨架（manifest + plugin.py + README）。 */
export default function PluginWizard(props: {
  open: boolean
  onClose: () => void
  onCreated: () => void
}) {
  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [desc, setDesc] = useState('')
  const [events, setEvents] = useState('room.sample')
  const [perms, setPerms] = useState('read:store')
  const [result, setResult] = useState<{ dir?: string; files?: string[] } | null>(null)

  const create = useAction(async () => {
    const r = await api.post<{ dir?: string; files?: string[] }>('/api/plugins/scaffold', {
      plugin_id: id.trim(),
      name: name.trim(),
      description: desc.trim(),
      events: events.split(',').map((s) => s.trim()).filter(Boolean),
      permissions: perms.split(',').map((s) => s.trim()).filter(Boolean),
    })
    setResult(r)
    props.onCreated()
    return r
  })

  const close = () => {
    if (create.busy) return
    setResult(null)
    create.clear()
    props.onClose()
  }

  return (
    <Modal
      open={props.open}
      title={t('pwiz.title')}
      onClose={close}
      width={620}
      footer={
        <>
          <Button kind="ghost" onClick={close}>
            {t('common.close')}
          </Button>
          <Button
            kind="primary"
            busy={create.busy}
            disabled={!id.trim()}
            onClick={() => void create.run()}
          >
            {t('pwiz.generate')}
          </Button>
        </>
      }
    >
      <div className="muted hint" style={{ marginBottom: 8 }}>
        {t('pwiz.hint')}
      </div>
      <Field label="plugin_id" hint="小写字母/数字/._-，3-49 位，例如 my.watch">
        <Input value={id} onChange={setId} placeholder="my.watch" />
      </Field>
      <Field label={t('pwiz.name')}>
        <Input value={name} onChange={setName} placeholder={t('pwiz.namePh')} />
      </Field>
      <Field label={t('pwiz.desc')}>
        <Textarea value={desc} onChange={setDesc} rows={2} placeholder={t('pwiz.descPh')} />
      </Field>
      <Field label={t('pwiz.events')} hint="room.sample / alert.fired / im.message ...">
        <Input value={events} onChange={setEvents} />
      </Field>
      <Field label={t('pwiz.perms')} hint={t('pwiz.permsHint')}>
        <Input value={perms} onChange={setPerms} />
      </Field>
      {create.error ? <ErrorBox error={create.error} /> : null}
      {result?.dir ? (
        <div className="muted" style={{ marginTop: 8 }}>
          {t('pwiz.done')}：<code className="mono">{result.dir}</code>
          <br />
          {t('pwiz.files')}：{(result.files || []).join(', ')}
        </div>
      ) : null}
    </Modal>
  )
}
