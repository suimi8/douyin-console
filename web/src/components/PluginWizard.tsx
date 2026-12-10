import { useState } from 'react'
import { api, useAction } from '../api'
import { usePlatform } from '../PlatformContext'
import { t } from '../i18n'
import { Button, ErrorBox, Field, Input, Modal, Textarea } from './ui'

/** 在插件市场目录生成最小插件骨架（manifest + plugin.py + README），支持指定目标平台。 */
export default function PluginWizard(props: {
  open: boolean
  onClose: () => void
  onCreated: () => void
}) {
  const { platforms, activePlatform } = usePlatform()
  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [desc, setDesc] = useState('')
  const [targetPlatform, setTargetPlatform] = useState<string>(
    activePlatform && activePlatform !== 'all' ? activePlatform : 'global',
  )
  const [events, setEvents] = useState('room.sample')
  const [perms, setPerms] = useState('read:store')
  const [result, setResult] = useState<{ dir?: string; files?: string[] } | null>(null)

  const create = useAction(async () => {
    const r = await api.post<{ dir?: string; files?: string[] }>('/api/plugins/scaffold', {
      plugin_id: id.trim(),
      name: name.trim(),
      description: desc.trim(),
      platform: targetPlatform || 'global',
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
      <Field label="plugin_id" hint="小写字母/数字/._-，3-49 位，例如 xhs.note.watch">
        <Input value={id} onChange={setId} placeholder="xhs.note.watch" />
      </Field>
      <Field label="目标平台 (platform)" hint="决定该插件归属哪个平台的插件生态；选「全平台通用」则在所有平台下均可用">
        <select
          className="input"
          value={targetPlatform}
          onChange={(e) => setTargetPlatform(e.target.value)}
        >
          <option value="global">🌐 全平台通用 (global)</option>
          {platforms.map((p) => (
            <option key={p.platform_id} value={p.platform_id}>
              {p.icon} {p.name} ({p.platform_id})
            </option>
          ))}
        </select>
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
