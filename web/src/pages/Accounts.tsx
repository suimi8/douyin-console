import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t, useLang } from '../i18n'
import AccountCard, { parseCookieInput } from '../components/AccountCard'
import type { AccountsResp } from '../components/AccountCard'
import AccountTaskPanel from '../components/AccountTaskPanel'
import { usePermissions } from '../hooks/usePermissions'
import {
  Async,
  Badge,
  Button,
  Card,
  ErrorBox,
  Field,
  Grid,
  Input,
  Page,
  Stack,
  Textarea,
} from '../components/ui'

export default function Accounts() {
  useLang()
  const { reload: reloadAccounts } = useAccount()
  const q = useQuery<AccountsResp>(() => api.get<AccountsResp>('/api/accounts'), [])

  // Cookie 导入卡片表单状态
  const [cookieText, setCookieText] = useState('')
  const [label, setLabel] = useState('')
  const [note, setNote] = useState('')
  const [groupName, setGroupName] = useState('')
  const [proxyUrl, setProxyUrl] = useState('')
  const [roleTag, setRoleTag] = useState('monitor')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [okMsg, setOkMsg] = useState<string | null>(null)

  const { canAddAccount, maxAccounts } = usePermissions()
  const accounts = q.data?.accounts ?? []
  const canAdd = canAddAccount(accounts.length)

  const refresh = () => {
    q.reload()
    reloadAccounts()
  }

  // 实时解析提取关键凭据
  const detectedKeys = (() => {
    if (!cookieText.trim()) return null
    try {
      const parsed = parseCookieInput(cookieText)
      const count = Object.keys(parsed).length
      return {
        ok: true,
        count,
        hasSessionid: Boolean(parsed.sessionid || parsed.sessionid_ss),
        hasUifid: Boolean(parsed.UIFID || parsed.uifid || parsed.UIFID_TEMP),
        hasWebid: Boolean(parsed.webid || parsed.ttwid),
        hasMsToken: Boolean(parsed.msToken),
        hasUid: Boolean(parsed.PhoneResumeUidCacheV1 || parsed.passport_assist_user || parsed.uid_tt),
      }
    } catch (e) {
      return { ok: false, error: (e as Error).message }
    }
  })()

  const handleImport = async () => {
    if (!cookieText.trim()) return
    setBusy(true)
    setErr(null)
    setOkMsg(null)

    try {
      const cookies = parseCookieInput(cookieText)
      const r = await api.post<{ account?: { account_id?: string } }>('/api/accounts', {
        label: label.trim() || `账号_${Date.now().toString().slice(-4)}`,
        cookies,
        note: note.trim() || 'Cookie 导入',
        group_name: groupName.trim() || '默认矩阵分组',
        proxy_url: proxyUrl.trim() ? proxyUrl.trim() : null,
        role_tags: [roleTag],
      })
      setOkMsg(t('acc.added', { id: r.account?.account_id ?? '' }))
      setCookieText('')
      setLabel('')
      setNote('')
      setProxyUrl('')
      refresh()
    } catch (e: any) {
      setErr(e instanceof ApiError ? e : new ApiError(0, String(e)))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Page
      title={t('acc.title')}
      desc="账号凭证持久化隔离保存于本地 (console/data/accounts.json)，每个账号完全独立。"
      actions={<Badge tone="neutral">{t('acc.count', { n: accounts.length })}</Badge>}
    >
      <Stack>
        {q.data?.store_error && (
          <div className="errbox" role="alert">
            <div className="errbox-hd"><strong>账号库不可写</strong></div>
            <div className="muted hint">
              账号文件无法解密或无法读取：{q.data.store_error}
            </div>
          </div>
        )}

        {/* 核心：账号托管额度控制 (未达上限时渲染导入卡片，已达上限彻底隐藏表单控件) */}
        {!canAdd ? (
          <Card title="账号托管配额已达上限">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '8px 2px', flexWrap: 'wrap', gap: 12 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                <span style={{ fontSize: 24 }}>🔒</span>
                <div>
                  <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)' }}>
                    当前账号托管已达上限 ({accounts.length} / {maxAccounts} 个)
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4 }}>
                    当前会员等级最多允许托管 {maxAccounts} 个账号。如需托管更多抖音矩阵号，请在个人管理中心升级会员等级或删除闲置账号。
                  </div>
                </div>
              </div>
              <Link to="/user/vip" className="btn btn-secondary" style={{ fontSize: 13, textDecoration: 'none', whiteSpace: 'nowrap' }}>
                查看会员特权
              </Link>
            </div>
          </Card>
        ) : (
          <Card
            title="导入 Cookie (多账号独立配置)"
            subtitle="粘贴浏览器导出的 Cookie 请求头 / cURL / JSON 字符串，系统自动识别关键物料并建号。"
          >
            <Stack>
              <Field label="Cookie 文本" hint="支持完整的 Cookie: 开头字符串、k=v; 分隔串或 JSON">
                <Textarea
                  value={cookieText}
                  onChange={setCookieText}
                  placeholder="粘贴包含 sessionid, UIFID, webid 的完整 Cookie 串..."
                  rows={4}
                  disabled={busy}
                />
              </Field>

              {/* 关键物料识别指示器 */}
              {detectedKeys && detectedKeys.ok && (
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                  <span className="muted hint">已识别 {detectedKeys.count} 项 Cookie:</span>
                  <Badge tone={detectedKeys.hasSessionid ? 'ok' : 'bad'}>
                    sessionid: {detectedKeys.hasSessionid ? '✓ 存在' : '✗ 缺失'}
                  </Badge>
                  <Badge tone={detectedKeys.hasUifid ? 'ok' : 'bad'}>
                    UIFID: {detectedKeys.hasUifid ? '✓ 存在' : '✗ 缺失'}
                  </Badge>
                  <Badge tone={detectedKeys.hasWebid ? 'ok' : 'warn'}>
                    webid: {detectedKeys.hasWebid ? '✓ 存在' : '自动生成'}
                  </Badge>
                  <Badge tone={detectedKeys.hasMsToken ? 'ok' : 'neutral'}>
                    msToken: {detectedKeys.hasMsToken ? '✓ 存在' : '全局缓存'}
                  </Badge>
                </div>
              )}

              <div className="form-grid">
                <Field label="账号备注 / 标签">
                  <Input
                    value={label}
                    onChange={setLabel}
                    placeholder="例如: 主账号 / 运营号 A"
                    disabled={busy}
                  />
                </Field>
                <Field label="矩阵分组">
                  <Input
                    value={groupName}
                    onChange={setGroupName}
                    placeholder="默认矩阵分组"
                    disabled={busy}
                  />
                </Field>
                <Field label="矩阵角色定位">
                  <select
                    value={roleTag}
                    onChange={(e) => setRoleTag(e.target.value)}
                    disabled={busy}
                    style={{
                      padding: '8px 12px',
                      borderRadius: 'var(--radius)',
                      border: '1px solid var(--border)',
                      background: 'var(--card-bg)',
                      color: 'var(--fg)',
                      width: '100%',
                    }}
                  >
                    <option value="monitor">📡 监控采集号 (参与直播监控均摊调度)</option>
                    <option value="master">👑 主号 / 达人号</option>
                    <option value="commenter">💬 互动评论号</option>
                    <option value="service">🎧 私信客服号</option>
                  </select>
                </Field>
                <Field
                  label="独立代理 IP (可选)"
                  hint="当前没有独立代理 IP 请留空！留空时系统默认直连本机网络"
                >
                  <Input
                    value={proxyUrl}
                    onChange={setProxyUrl}
                    placeholder="留空即直连本机 (无代理无需填写)"
                    disabled={busy}
                  />
                </Field>
              </div>

              <div className="hstack">
                <Button
                  kind="primary"
                  busy={busy}
                  disabled={!cookieText.trim() || busy || (detectedKeys?.ok === false)}
                  onClick={handleImport}
                >
                  导入并保存账号
                </Button>
                {okMsg && <Badge tone="ok">{okMsg}</Badge>}
              </div>

              {err && <ErrorBox error={err} onRetry={() => setErr(null)} />}
            </Stack>
          </Card>
        )}

        {/* 账号独立列表 */}
        <Card
          title={t('acc.list.title')}
          subtitle="每个账号环境与物料相互隔离，点击「设为默认」可快速切换当前上下文"
          actions={
            <Button size="sm" kind="ghost" busy={q.loading} onClick={refresh}>
              {t('acc.btn.refresh')}
            </Button>
          }
        >
          <Async loading={q.loading} error={q.error} data={q.data} onRetry={refresh}>
            {() => (
              <>
                <Grid min={380}>
                  {accounts.map((a) => (
                    <AccountCard
                      key={a.account_id}
                      account={a}
                      onChanged={refresh}
                      isDefault={Boolean(a.is_default)}
                    />
                  ))}
                </Grid>
                {accounts.length === 0 && (
                  <div className="muted hint" style={{ textAlign: 'center', padding: '24px 0' }}>
                    暂无账号，请在上方粘贴 Cookie 导入新账号
                  </div>
                )}
              </>
            )}
          </Async>
        </Card>

        {/* 账号守护任务面板 */}
        <Card
          title={t('acc.task.card_title')}
          subtitle={t('acc.task.card_subtitle')}
        >
          <Async loading={q.loading} error={q.error} data={q.data} onRetry={refresh}>
            {() => (
              <Grid min={380}>
                {accounts.map((a) => (
                  <AccountTaskPanel key={a.account_id} account={a} accounts={accounts} />
                ))}
              </Grid>
            )}
          </Async>
        </Card>
      </Stack>
    </Page>
  )
}
