import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t, useLang } from '../i18n'
import AccountCard, { parseCookieInput } from '../components/AccountCard'
import type { AccountsResp } from '../components/AccountCard'
import AccountTaskPanel from '../components/AccountTaskPanel'
import QrLogin from '../components/QrLogin'
import { toast } from '../components/Toast'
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

export default function Accounts(props?: { embedded?: boolean }) {
  useLang()
  const embedded = Boolean(props?.embedded)
  const { reload: reloadAccounts } = useAccount()
  const q = useQuery<AccountsResp>(() => api.get<AccountsResp>('/api/accounts'), [])

  // 视图切换：账号卡片 | 同步任务
  const [view, setView] = useState<'cards' | 'tasks'>('cards')
  // 新增抽屉：'auto' 在确认无账号时自动展开 Cookie 导入，有账号时默认折叠；可手动切 'cookie' / 'qr' / 'closed'
  const [drawer, setDrawer] = useState<'auto' | 'cookie' | 'qr' | 'closed'>('auto')

  // Cookie 导入表单状态
  const [cookieText, setCookieText] = useState('')
  const [label, setLabel] = useState('')
  const [note, setNote] = useState('')
  const [groupName, setGroupName] = useState('')
  const [proxyUrl, setProxyUrl] = useState('')
  const [roleTag, setRoleTag] = useState('monitor')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [okMsg, setOkMsg] = useState<string | null>(null)

  const { canAddAccount, maxAccounts, isAdmin } = usePermissions()
  const accounts = q.data?.accounts ?? []
  const canAdd = canAddAccount(accounts.length)

  const showCookieDrawer =
    canAdd &&
    (drawer === 'cookie' ||
      (drawer === 'auto' && !q.loading && q.data !== null && accounts.length === 0))
  const showQrDrawer = canAdd && drawer === 'qr'

  const usableCount = accounts.filter(
    (a) => a.enabled !== false && a.material?.usable === true,
  ).length
  const needRenewCount = accounts.filter(
    (a) => a.enabled !== false && a.material?.usable === false,
  ).length
  const disabledCount = accounts.filter((a) => a.enabled === false).length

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
      const msg = t('acc.added', { id: r.account?.account_id ?? '' })
      setOkMsg(msg)
      toast.success(msg, { title: '账号导入成功' })
      setCookieText('')
      setLabel('')
      setNote('')
      setProxyUrl('')
      setDrawer('closed')
      refresh()
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e)
      setErr(e instanceof ApiError ? e : new ApiError(0, msg, undefined, 'validation'))
    } finally {
      setBusy(false)
    }
  }

  const toggleDrawer = (target: 'qr' | 'cookie') => {
    if (!canAdd) {
      toast.warn(`当前托管账号已达上限 (${accounts.length} / ${maxAccounts} 个)，请升级会员或清理闲置账号。`, {
        title: '配额已满',
      })
      return
    }
    if (target === 'cookie') {
      setDrawer(showCookieDrawer ? 'closed' : 'cookie')
    } else {
      setDrawer(showQrDrawer ? 'closed' : 'qr')
    }
  }

  const body = (
    <Stack gap={16}>
      {/* 顶部紧凑工具条 */}
      <div className="acct-toolbar">
        <div className="acct-toolbar-left">
          <div className="acct-toolbar-title">
            托管抖音号列表 · 共 <strong>{accounts.length}</strong> 个账号
          </div>
          <div className="acct-summary-strip">
            <span className="acct-summary-pill is-ok">有效 {usableCount}</span>
            {needRenewCount > 0 && (
              <span className="acct-summary-pill is-warn">需续期 {needRenewCount}</span>
            )}
            {disabledCount > 0 && (
              <span className="acct-summary-pill is-muted">停用 {disabledCount}</span>
            )}
            <span className="acct-summary-pill">
              配额 {isAdmin ? '无限制' : `${accounts.length} / ${maxAccounts}`}
            </span>
          </div>
        </div>

        <div className="acct-toolbar-right">
          <Button
            size="sm"
            kind={showQrDrawer ? 'primary' : 'default'}
            disabled={!canAdd}
            title={canAdd ? '抖音 APP 扫码新增托管账号' : '已达账号托管配额上限'}
            onClick={() => toggleDrawer('qr')}
          >
            📱 扫码新增
          </Button>
          <Button
            size="sm"
            kind={showCookieDrawer ? 'primary' : 'default'}
            disabled={!canAdd}
            title={canAdd ? '粘贴浏览器 Cookie 快速导入账号' : '已达账号托管配额上限'}
            onClick={() => toggleDrawer('cookie')}
          >
            📋 导入 Cookie
          </Button>
          <Button size="sm" kind="ghost" busy={q.loading} onClick={refresh}>
            🔄 {t('acc.btn.refresh')}
          </Button>

          <div className="acct-view-toggle" role="tablist" aria-label="视图切换">
            <button
              type="button"
              role="tab"
              aria-selected={view === 'cards'}
              className={'acct-view-btn' + (view === 'cards' ? ' on' : '')}
              onClick={() => setView('cards')}
            >
              账号卡片
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={view === 'tasks'}
              className={'acct-view-btn' + (view === 'tasks' ? ' on' : '')}
              onClick={() => setView('tasks')}
            >
              同步任务
            </button>
          </div>
        </div>
      </div>

      {q.data?.store_error && (
        <div className="errbox" role="alert">
          <div className="errbox-hd"><strong>账号库不可写</strong></div>
          <div className="muted hint">
            账号文件无法解密或无法读取：{q.data.store_error}
          </div>
        </div>
      )}

      {/* 账号托管配额已达上限提示 */}
      {!canAdd && (
        <Card title="账号托管配额已达上限">
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '4px 2px', flexWrap: 'wrap', gap: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
              <span style={{ fontSize: 22 }}>🔒</span>
              <div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)' }}>
                  当前账号托管已达上限 ({accounts.length} / {maxAccounts} 个)
                </div>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4 }}>
                  当前会员等级最多允许托管 {maxAccounts} 个账号。如需托管更多抖音矩阵号，请升级会员等级或删除闲置账号。
                </div>
              </div>
            </div>
            <Link to="/user/vip" className="btn btn-secondary" style={{ fontSize: 13, textDecoration: 'none', whiteSpace: 'nowrap' }}>
              查看会员特权
            </Link>
          </div>
        </Card>
      )}

      {/* 可折叠抽屉 1：扫码新增 */}
      {showQrDrawer && (
        <div className="acct-drawer">
          <div className="acct-drawer-hd">
            <span>📱 抖音 APP 扫码新增托管账号</span>
            <Button size="sm" kind="ghost" onClick={() => setDrawer('closed')}>
              收起 ✕
            </Button>
          </div>
          <QrLogin
            onImported={() => {
              toast.success('扫码登录成功，已自动加入托管抖音号列表！', { title: '扫码成功' })
              setDrawer('closed')
              refresh()
            }}
          />
        </div>
      )}

      {/* 可折叠抽屉 2：导入 Cookie */}
      {showCookieDrawer && (
        <Card
          title="导入账号 Cookie (多账号独立配置)"
          subtitle="粘贴浏览器导出的 Cookie 请求头 / cURL / JSON 字符串，系统自动识别关键物料并建号。"
          actions={
            accounts.length > 0 ? (
              <Button size="sm" kind="ghost" onClick={() => setDrawer('closed')}>
                收起 ✕
              </Button>
            ) : undefined
          }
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
                  className="input"
                  value={roleTag}
                  onChange={(e) => setRoleTag(e.target.value)}
                  disabled={busy}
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
                disabled={!cookieText.trim() || busy || detectedKeys?.ok === false}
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

      {/* 主视图：账号卡片 OR 同步任务 */}
      {view === 'cards' ? (
        <Async loading={q.loading} error={q.error} data={q.data} onRetry={refresh}>
          {() => (
            <>
              {accounts.length > 0 ? (
                <Grid min={380}>
                  {accounts.map((a) => (
                    <AccountCard
                      key={a.account_id}
                      account={a}
                      onChanged={refresh}
                      isDefault={Boolean(a.is_default)}
                      mstoken={q.data?.mstoken}
                    />
                  ))}
                </Grid>
              ) : (
                <Card>
                  <div className="muted hint" style={{ textAlign: 'center', padding: '28px 0' }}>
                    暂无托管抖音账号，点击上方「📱 扫码新增」或在导入面板粘贴 Cookie 即可快速绑定
                  </div>
                </Card>
              )}
            </>
          )}
        </Async>
      ) : (
        <Card
          title={t('acc.task.card_title')}
          subtitle={t('acc.task.card_subtitle')}
        >
          <Async loading={q.loading} error={q.error} data={q.data} onRetry={refresh}>
            {() =>
              accounts.length > 0 ? (
                <Grid min={380}>
                  {accounts.map((a) => (
                    <AccountTaskPanel key={a.account_id} account={a} accounts={accounts} />
                  ))}
                </Grid>
              ) : (
                <div className="muted hint" style={{ textAlign: 'center', padding: '24px 0' }}>
                  暂无托管账号，请先切换到「账号卡片」添加抖音账号
                </div>
              )
            }
          </Async>
        </Card>
      )}
    </Stack>
  )

  if (embedded) {
    return body
  }

  return (
    <Page
      title={t('acc.title')}
      desc="账号凭证持久化隔离保存于本地 (console/data/accounts.json)，每个账号完全独立。"
      actions={<Badge tone="neutral">{t('acc.count', { n: accounts.length })}</Badge>}
    >
      {body}
    </Page>
  )
}
