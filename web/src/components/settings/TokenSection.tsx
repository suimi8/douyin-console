// 控制台鉴权 (阶段1-③): 后端全 API 启用 Token 鉴权后, 用户把
// console/data/console.token 的内容粘贴到这里, api.ts 会在每个请求
// 自动带上 X-Console-Token 头。Token 只存 localStorage, 不落任何后端存储。
import { useState } from 'react'
import { Badge, Button, Card, Field, Input, Row } from '../ui'
import { t } from '../../i18n'
import { getConsoleToken, setConsoleToken } from '../../api'

export function TokenSection() {
  const [val, setVal] = useState(getConsoleToken())
  const configured = getConsoleToken() !== ''

  const save = () => {
    setConsoleToken(val.trim())
    setVal(val.trim())
  }
  const clear = () => {
    setConsoleToken('')
    setVal('')
  }

  return (
    <Card
      title={t('set.token.title')}
      subtitle="后端 API 已启用 Token 鉴权, 所有请求需携带 Token"
      actions={
        <Badge tone={configured ? 'ok' : 'warn'}>
          {configured ? t('set.token.ok') : t('set.token.missing')}
        </Badge>
      }
    >
      <Field
        label={t('set.token.label')}
        hint={
          <>
            在运行 console 的机器上执行{' '}
            <code>cat console/data/console.token</code>, 把输出内容粘贴到这里
            (也可用环境变量 DY_CONSOLE_TOKEN 在服务端覆盖)。Token 仅保存在本浏览器
            localStorage, 更换浏览器需重新粘贴。
          </>
        }
      >
        <Row>
          <Input
            value={val}
            onChange={setVal}
            type="password"
            placeholder={t('set.token.ph')}
          />
          <Button onClick={save} disabled={!val.trim()}>
            {t('common.save')}
          </Button>
          <Button onClick={clear} disabled={!configured}>
            {t('common.clear')}
          </Button>
        </Row>
      </Field>
    </Card>
  )
}