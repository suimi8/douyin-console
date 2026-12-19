import { useState } from 'react'
import { getActiveAccountId, getConsoleToken } from '../api'
import { Button } from './ui'
import { usePermissions } from '../hooks/usePermissions'
import { t, useLang } from '../i18n'

/** 触发浏览器下载后端导出文件（带鉴权头，不可直接用 <a href>）。 */
export function ExportButton(props: {
  kind: string
  fmt?: 'csv' | 'xlsx'
  params?: Record<string, string | number | undefined>
  label?: string
  size?: 'sm' | 'md'
}) {
  useLang()
  const { can } = usePermissions()
  const canExport = can('export_csv')

  const fmt = props.fmt || 'csv'
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  // 零信任要求：无权限直接不显示前端 UI
  if (!canExport) {
    return null
  }

  const go = async () => {
    setBusy(true)
    setErr('')
    try {
      const qs = new URLSearchParams()
      for (const [k, v] of Object.entries(props.params || {})) {
        if (v !== undefined && v !== '') qs.set(k, String(v))
      }
      const accountId = getActiveAccountId()
      if (accountId && !qs.has('account_id')) qs.set('account_id', accountId)
      const token = getConsoleToken()
      const res = await fetch(
        `/api/export/${encodeURIComponent(props.kind)}.${fmt}${qs.toString() ? '?' + qs.toString() : ''}`,
        { headers: token ? { 'X-Console-Token': token } : {} },
      )
      if (!res.ok) {
        let msg = await res.text()
        try {
          const j = JSON.parse(msg)
          if (j.detail) msg = j.detail
        } catch {}
        throw new Error(msg.slice(0, 140))
      }
      const blob = await res.blob()
      // 文件名用后端 Content-Disposition 里的 filename, 兜底 kind.fmt
      const cd = res.headers.get('Content-Disposition') || ''
      const m = /filename="?([^";]+)"?/.exec(cd)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = m ? m[1] : `${props.kind}.${fmt}`
      a.click()
      URL.revokeObjectURL(url)
    } catch (e: any) {
      setErr(e.message || String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
      <Button
        size={props.size || 'sm'}
        busy={busy}
        onClick={() => void go()}
      >
        <span>{props.label || (fmt === 'xlsx' ? t('shell.export.xlsx') : t('shell.export.csv'))}</span>
      </Button>
      {err ? <span className="muted hint" style={{ color: 'var(--bad)' }}>{err.slice(0, 60)}</span> : null}
    </span>
  )
}
