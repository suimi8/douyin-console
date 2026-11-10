/**
 * 推流画面控制面板：背景、纯净锁定、鼠标隐藏时长与画面重载。
 *
 * 推流页（`/live/whale-cast`）不渲染任何控件，只轮询同一份后端状态，
 * 因此这里的每次改动都会在 2 秒内同步到推流画面。
 */
import { useEffect, useState } from 'react'
import { t } from '../i18n'
import { Button } from './ui'
import type { CastBg } from '../lib/castMode'
import {
  CAST_CONTROL_POLL_MS, DEFAULT_CONTROL, fetchCastControl, postCastReload, putCastControl,
} from '../lib/castControl'
import type { CastControl } from '../lib/castControl'

const BGS: readonly CastBg[] = ['whale_page', 'green', 'blue', 'black', 'white']

const BG_KEY: Record<CastBg, string> = {
  whale_page: 'cast.bg.whale_page',
  green: 'cast.bg.green',
  blue: 'cast.bg.blue',
  black: 'cast.bg.black',
  white: 'cast.bg.white',
}

export default function LiveCastPanel({ open }: { open: boolean }) {
  const [ctl, setCtl] = useState<CastControl>(DEFAULT_CONTROL)
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    let alive = true
    let timer: number | null = null
    let ctlAbort: AbortController | null = null

    const tick = (): void => {
      if (!alive) return
      ctlAbort?.abort()
      ctlAbort = new AbortController()
      void fetchCastControl(ctlAbort.signal).then((next) => {
        if (!alive || !next) return
        setCtl(next)
      }).finally(() => {
        if (alive) timer = window.setTimeout(tick, CAST_CONTROL_POLL_MS)
      })
    }
    void tick()
    return () => {
      alive = false
      ctlAbort?.abort()
      if (timer !== null) window.clearTimeout(timer)
    }
  }, [open])

  const apply = (patch: Partial<CastControl>): void => {
    setBusy(true)
    setMsg('')
    void putCastControl(patch)
      .then((next) => {
        if (next) setCtl(next)
        else setMsg(t('cast.ctl.failed'))
      })
      .finally(() => setBusy(false))
  }

  const reload = (): void => {
    setBusy(true)
    setMsg('')
    void postCastReload()
      .then((next) => {
        if (next) { setCtl(next); setMsg(t('cast.ctl.reloaded')) }
        else setMsg(t('cast.ctl.failed'))
      })
      .finally(() => setBusy(false))
  }

  return (
    <section style={{ borderTop: '1px solid var(--line, #2a2f3a)', paddingTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
        <b>{t('cast.ctl.title')}</b>
        <span className="muted" style={{ fontSize: 11 }}>{t('cast.ctl.hint')}</span>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
        {BGS.map((bg) => (
          <Button
            key={bg}
            size="sm"
            kind={ctl.bg === bg ? 'primary' : 'ghost'}
            disabled={busy}
            onClick={() => apply({ bg })}
          >
            {t(BG_KEY[bg])}
          </Button>
        ))}
        <Button
          size="sm"
          kind={ctl.lock_clean ? 'primary' : 'ghost'}
          disabled={busy}
          onClick={() => apply({ lock_clean: !ctl.lock_clean })}
        >
          {t('cast.bar.lock')}
        </Button>
        <Button
          size="sm"
          kind="ghost"
          disabled={busy}
          onClick={() => apply({ idle_hide_sec: ctl.idle_hide_sec >= 10 ? 1 : ctl.idle_hide_sec + 1 })}
        >
          {t('cast.bar.idle', { n: ctl.idle_hide_sec })}
        </Button>
        <Button size="sm" kind="ghost" busy={busy} onClick={reload}>
          {t('cast.bar.reprobe')}
        </Button>
      </div>

      {msg ? <div className="muted" style={{ fontSize: 11 }}>{msg}</div> : null}
    </section>
  )
}