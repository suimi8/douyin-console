// 控制台鉴权 Token：
//   - 已配置且无 401 时收起为紧凑单行状态条，减少视觉干扰；
//   - 未配置、401 异常或点击「修改」时自动展开输入框。
// Token 仅存本浏览器 localStorage，不落任何后端存储。
import { useState } from 'react'
import { getConsoleToken, setConsoleToken } from '../../api'
import { getLang, t, useLang } from '../../i18n'
import { toast } from '../Toast'
import { Badge, Button, Card, Field, Input, Row } from '../ui'

export function TokenSection(props: {
  forceExpanded?: boolean
  onTokenChanged?: () => void
} = {}) {
  useLang()
  const en = getLang() === 'en'

  const [val, setVal] = useState(getConsoleToken())
  const [configured, setConfigured] = useState(() => getConsoleToken() !== '')
  const [editing, setEditing] = useState(false)

  const expanded = props.forceExpanded || !configured || editing

  const save = () => {
    const trimmed = val.trim()
    setConsoleToken(trimmed)
    setVal(trimmed)
    setConfigured(trimmed !== '')
    setEditing(false)
    toast.success(
      en ? 'Console auth token saved to localStorage' : '控制台鉴权 Token 已保存至本机浏览器',
    )
    props.onTokenChanged?.()
  }

  const clear = () => {
    setConsoleToken('')
    setVal('')
    setConfigured(false)
    setEditing(false)
    toast.info(en ? 'Console auth token cleared' : '已清除控制台鉴权 Token')
    props.onTokenChanged?.()
  }

  if (!expanded) {
    return (
      <div className="set-token-bar">
        <div className="set-token-bar-left">
          <span>🔑</span>
          <span>{t('set.token.title')}</span>
          <Badge tone="ok">{t('set.token.ok')}</Badge>
          <span className="muted hint" style={{ fontWeight: 400 }}>
            {en ? 'Stored locally in browser (X-Console-Token)' : '已通过本地浏览器自动附带 X-Console-Token'}
          </span>
        </div>
        <div className="set-token-bar-actions">
          <Button size="sm" kind="ghost" onClick={() => setEditing(true)}>
            {en ? 'Modify' : '修改'}
          </Button>
          <Button size="sm" kind="ghost" onClick={clear}>
            {t('common.clear')}
          </Button>
        </div>
      </div>
    )
  }

  return (
    <Card
      title={`🔑 ${t('set.token.title')}`}
      subtitle={
        en
          ? 'Backend API requires X-Console-Token (auto-expanded when missing or unauthorized)'
          : '后端 API 已启用 Token 鉴权，所有请求需携带 X-Console-Token（未配置或 401 时自动展开）'
      }
      actions={
        <div className="hstack" style={{ gap: 6 }}>
          <Badge tone={configured ? 'ok' : 'warn'}>
            {configured ? t('set.token.ok') : t('set.token.missing')}
          </Badge>
          {configured && !props.forceExpanded && (
            <Button size="sm" kind="ghost" onClick={() => setEditing(false)}>
              {t('common.cancel')}
            </Button>
          )}
        </div>
      }
    >
      <Field
        label={t('set.token.label')}
        hint={
          en ? (
            <>
              Run <code>cat console/data/console.token</code> on the console host and paste it here
              (or override via env <code>DY_CONSOLE_TOKEN</code>). Stored only in browser
              localStorage.
            </>
          ) : (
            <>
              在运行 console 的机器上执行 <code>cat console/data/console.token</code>
              ，把输出内容粘贴到这里（也可用环境变量 <code>DY_CONSOLE_TOKEN</code> 在服务端覆盖）。Token
              仅保存在本浏览器 localStorage。
            </>
          )
        }
      >
        <Row>
          <Input
            value={val}
            onChange={setVal}
            type="password"
            placeholder={t('set.token.ph')}
          />
          <Button kind="primary" onClick={save} disabled={!val.trim()}>
            {t('common.save')}
          </Button>
          <Button kind="ghost" onClick={clear} disabled={!configured}>
            {t('common.clear')}
          </Button>
        </Row>
      </Field>
    </Card>
  )
}
