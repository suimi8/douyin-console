// 个人管理面板 → 「托管账号」统一管理中心（所有平台账号登录、扫码、Cookie 导入与登录态体检唯一入口）。
//
// 平台子 Tab 设计：
//   - 🌐 全部平台：跨平台托管总览与快速入口；
//   - 🎵 抖音：抖音 APP 扫码登录、Cookie 导入、同步任务与抖音账号池；
//   - 📕 小红书：小红书 XYS_ 协议扫码登录、协议引擎/user/me/permit 体检、Cookie 导入与小红书账号池；
//   - 📺 B站 / ⚡ 快手 / 📹 视频号：对应平台 Cookie 规范导入、一键批量检测登录态与账号池管理；
// 支持通过左侧子 Tab 路由 /user/accounts/<id>（并兼容旧 ?platform=<id>）从任意创作面板一键直达对应平台登录页。

import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { ApiError, api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { usePlatform } from '../PlatformContext'
import { t, useLang } from '../i18n'
import AccountCard, { parseCookieInput } from '../components/AccountCard'
import type { AccountsResp } from '../components/AccountCard'
import AccountTaskPanel from '../components/AccountTaskPanel'
import QrLogin from '../components/QrLogin'
import XhsAccountLoginPanel from '../components/XhsAccountLoginPanel'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from '../components/StepWizard'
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
  Mono,
  Page,
  Stack,
  Textarea,
} from '../components/ui'

type CookieImportStep = 'platform' | 'cookie' | 'meta' | 'commit'

const ROLE_LABELS: Record<string, string> = {
  monitor: '📡 监控采集号 (参与均摊调度)',
  master: '👑 主号 / 达人号',
  commenter: '💬 互动评论号',
  service: '🎧 私信客服号',
}

export default function Accounts(props?: { embedded?: boolean }) {
  useLang()
  const embedded = Boolean(props?.embedded)
  const { reload: reloadAccounts } = useAccount()
  const { platforms, getPlatformMeta } = usePlatform()
  const loc = useLocation()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const q = useQuery<AccountsResp>(() => api.get<AccountsResp>('/api/accounts'), [])

  // 视图切换：账号卡片 | 同步任务（仅抖音/全部平台显示同步任务）
  const [view, setView] = useState<'cards' | 'tasks'>('cards')

  // 从左侧子 Tab 路由 /user/accounts/<platform_id> 提取当前所属平台（兼容旧 ?platform= 参数）
  const pathPlat = loc.pathname.startsWith('/user/accounts/')
    ? decodeURIComponent(loc.pathname.slice('/user/accounts/'.length).split('/')[0] || '').trim().toLowerCase()
    : ''
  const queryPlat = (searchParams.get('platform') || '').trim().toLowerCase()
  const platformFilter = pathPlat || queryPlat || 'all'

  // 登录/导入抽屉：'closed' | 'cookie' | 'qr' | 'xhs_qr'
  const [drawer, setDrawer] = useState<'closed' | 'cookie' | 'qr' | 'xhs_qr'>('closed')

  // Cookie 导入表单状态
  const [importPlatform, setImportPlatform] = useState<string>(
    platformFilter !== 'all' ? platformFilter : 'douyin',
  )
  const [cookieStep, setCookieStep] = useState<CookieImportStep>('platform')
  const cookieFlowKey = `login.cookie_import.${importPlatform}`
  const [cookieFlowMode] = useStepFlowMode(cookieFlowKey)
  const [cookieText, setCookieText] = useState('')
  const [label, setLabel] = useState('')
  const [note, setNote] = useState('')
  const [groupName, setGroupName] = useState('')
  const [proxyUrl, setProxyUrl] = useState('')
  const [roleTag, setRoleTag] = useState('monitor')
  const [busy, setBusy] = useState(false)
  const [batchCheckBusy, setBatchCheckBusy] = useState(false)
  const [postCheckBusy, setPostCheckBusy] = useState(false)
  const [lastImported, setLastImported] = useState<{ accountId: string; platform: string } | null>(null)
  const [postCheckRes, setPostCheckRes] = useState<{ ok: boolean; msg: string } | null>(null)
  const [err, setErr] = useState<ApiError | null>(null)
  const [okMsg, setOkMsg] = useState<string | null>(null)

  // 左侧子 Tab 切换平台时同步重置抽屉与导入目标平台
  useEffect(() => {
    setErr(null)
    setOkMsg(null)
    setLastImported(null)
    setPostCheckRes(null)
    setCookieStep('platform')
    if (platformFilter !== 'all') {
      setImportPlatform(platformFilter)
      if (platformFilter !== 'douyin') setView('cards')
      setDrawer(platformFilter === 'xiaohongshu' ? 'xhs_qr' : 'closed')
    } else {
      setDrawer('closed')
    }
  }, [platformFilter])

  const selectPlatformTab = (pid: string) => {
    if (pid === 'all') navigate('/user/accounts')
    else navigate(`/user/accounts/${encodeURIComponent(pid)}`)
  }

  const { canAddAccount, maxAccounts, isAdmin } = usePermissions()
  const allAccounts = q.data?.accounts ?? []
  const accounts =
    platformFilter === 'all'
      ? allAccounts
      : allAccounts.filter(
          (a) => (String((a as { platform?: string }).platform || 'douyin').toLowerCase()) === platformFilter,
        )
  const canAdd = canAddAccount(allAccounts.length)
  const activePlatMeta = platformFilter !== 'all' ? getPlatformMeta(platformFilter) : null
  const importPlatMeta = getPlatformMeta(importPlatform)

  // 自动补齐历史已绑定但尚未抓取个人资料（头像/昵称）的账号，每个账号本会话仅静默触发一次
  const autoProfileTriedRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    const missingProfile = allAccounts.filter(
      (a) =>
        a.enabled !== false &&
        a.material?.usable === true &&
        !(a.profile && a.profile.nickname) &&
        !autoProfileTriedRef.current.has(a.account_id),
    )
    if (missingProfile.length === 0) return
    missingProfile.forEach((a) => autoProfileTriedRef.current.add(a.account_id))
    let cancelled = false
    void (async () => {
      let anyUpdated = false
      for (const a of missingProfile.slice(0, 5)) {
        try {
          const r = await api.post<{ ok?: boolean }>(
            `/api/accounts/${encodeURIComponent(a.account_id)}/refresh_profile`,
          )
          if (r?.ok) anyUpdated = true
        } catch {
          /* ignore */
        }
      }
      if (!cancelled && anyUpdated) {
        q.reload()
        reloadAccounts()
      }
    })()
    return () => {
      cancelled = true
    }
  }, [allAccounts])

  const isDouyinTab = platformFilter === 'douyin'
  const isXhsTab = platformFilter === 'xiaohongshu'
  const isOtherPlatTab = platformFilter !== 'all' && !isDouyinTab && !isXhsTab

  const showCookieDrawer = (canAdd || Boolean(okMsg)) && drawer === 'cookie'
  const showDouyinQrDrawer = drawer === 'qr'
  const showXhsLoginPanel =
    isXhsTab &&
    (drawer === 'xhs_qr' || (!q.loading && q.data !== null && accounts.length === 0 && drawer !== 'cookie'))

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
      const reqKeys = importPlatMeta?.required_cookies ?? []
      const missingReq = reqKeys.filter((k) => !parsed[k])
      return {
        ok: true as const,
        count,
        missingReq,
        hasSessionid: Boolean(parsed.sessionid || parsed.sessionid_ss),
        hasUifid: Boolean(parsed.UIFID || parsed.uifid || parsed.UIFID_TEMP),
        hasWebid: Boolean(parsed.webid || parsed.ttwid),
        hasMsToken: Boolean(parsed.msToken),
      }
    } catch (e) {
      return { ok: false as const, error: (e as Error).message }
    }
  })()

  const cookieStepDone = Boolean(
    detectedKeys?.ok &&
      (importPlatform === 'douyin'
        ? detectedKeys.hasSessionid && detectedKeys.hasUifid
        : (detectedKeys.missingReq?.length ?? 0) === 0),
  )

  const cookieWizardSteps = useMemo<WizardStepDef<CookieImportStep>[]>(
    () => [
      {
        id: 'platform',
        title: '确认平台与账号配额',
        desc: `${importPlatMeta?.name || importPlatform} · ${isAdmin ? '无限制配额' : `已用 ${allAccounts.length}/${maxAccounts}`}`,
        done: Boolean(importPlatform) && canAdd,
        badge: isAdmin ? '无限制' : `${allAccounts.length}/${maxAccounts}`,
      },
      {
        id: 'cookie',
        title: '粘贴并校验凭据 Cookie',
        desc:
          importPlatform === 'douyin'
            ? '需包含 sessionid 与 UIFID'
            : importPlatMeta?.required_cookies?.length
              ? `需包含 ${importPlatMeta.required_cookies.join(', ')}`
              : '粘贴浏览器完整 Cookie 串',
        done: cookieStepDone,
        badge: detectedKeys?.ok
          ? cookieStepDone
            ? `${detectedKeys.count} 项 ✓`
            : '缺必填键'
          : detectedKeys
            ? '解析失败'
            : '待粘贴',
      },
      {
        id: 'meta',
        title: '配置备注、角色与代理',
        desc: '备注名、矩阵分组、角色定位、代理与说明（可选）',
        optional: true,
        done: Boolean(label.trim() || groupName.trim() || roleTag),
        badge: label.trim() ? label.trim() : '可选',
      },
      {
        id: 'commit',
        title: '确认入库与登录态体检',
        desc: '核对摘要后写入账号池并可选立即检测登录态',
        done: Boolean(okMsg),
        unlocked: Boolean(importPlatform) && canAdd && cookieStepDone,
        lockReason: !canAdd
          ? `账号配额已满 (${allAccounts.length}/${maxAccounts})，请先清理或升级会员`
          : '请先在第 2 步粘贴并校验通过必填 Cookie',
        badge: okMsg ? '已入库 ✓' : detectedKeys?.ok ? '可入库' : '待校验',
      },
    ],
    [
      importPlatform,
      importPlatMeta,
      isAdmin,
      allAccounts.length,
      maxAccounts,
      canAdd,
      cookieStepDone,
      detectedKeys,
      label,
      groupName,
      roleTag,
      okMsg,
    ],
  )

  const handleImport = async () => {
    if (!cookieText.trim() || !canAdd || !detectedKeys?.ok) return
    setBusy(true)
    setErr(null)
    setOkMsg(null)
    setPostCheckRes(null)

    try {
      const targetPlat = importPlatform || 'douyin'
      const cookies = parseCookieInput(cookieText)
      const r = await api.post<{ account?: { account_id?: string } }>('/api/accounts', {
        label: label.trim() || `${importPlatMeta?.name || targetPlat}_${Date.now().toString().slice(-4)}`,
        cookies,
        platform: targetPlat,
        note: note.trim() || 'Cookie 导入',
        group_name: groupName.trim() || '默认矩阵分组',
        proxy_url: proxyUrl.trim() ? proxyUrl.trim() : null,
        role_tags: [roleTag],
      })
      const createdId = r.account?.account_id ?? ''
      const msg = t('acc.added', { id: createdId })
      setOkMsg(msg)
      setLastImported(createdId ? { accountId: createdId, platform: targetPlat } : null)
      toast.success(msg, { title: `${importPlatMeta?.name || targetPlat}账号导入成功` })
      setCookieText('')
      setLabel('')
      setNote('')
      setProxyUrl('')
      setCookieStep('commit')
      refresh()
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e)
      setErr(e instanceof ApiError ? e : new ApiError(0, msg, undefined, 'validation'))
    } finally {
      setBusy(false)
    }
  }

  const handleCheckImportedAccount = async () => {
    if (!lastImported?.accountId) return
    setPostCheckBusy(true)
    try {
      if (lastImported.platform === 'douyin') {
        const r = await api.get<{
          ok?: boolean
          status_code?: number | null
          uid?: string
          nickname?: string
          hint?: string
          error?: string
        }>(`/api/accounts/${encodeURIComponent(lastImported.accountId)}/login_check`)
        const ok = Boolean(r.ok)
        const msg = ok
          ? `登录有效${r.nickname ? ` · ${r.nickname}` : ''}${r.uid ? ` · uid=${r.uid}` : ''}`
          : (r.hint || r.error || `登录态未通过 (status=${r.status_code ?? '?'})`)
        setPostCheckRes({ ok, msg })
        if (ok) toast.success(msg, { title: '登录态体检通过' })
        else toast.warn(msg, { title: '登录态需核查' })
      } else {
        const r = await api.post<{
          ok?: boolean
          logged_in?: boolean
          nickname?: string
          uname?: string
          username?: string
          message?: string
          hint?: string
          error?: string
        }>(
          `/api/platforms/${encodeURIComponent(lastImported.platform)}/check_account`,
          { account_id: lastImported.accountId },
          undefined,
          25000,
        )
        const ok = typeof r.logged_in === 'boolean' ? r.logged_in : Boolean(r.ok)
        const nick = r.nickname || r.uname || r.username || ''
        const msg = ok
          ? `登录有效${nick ? ` · ${nick}` : ''}`
          : (r.message || r.hint || r.error || '登录态未通过或已过期')
        setPostCheckRes({ ok, msg })
        if (ok) toast.success(msg, { title: '登录态体检通过' })
        else toast.warn(msg, { title: '登录态需核查' })
      }
      refresh()
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e)
      setPostCheckRes({ ok: false, msg })
      toast.warn(msg, { title: '体检请求失败' })
    } finally {
      setPostCheckBusy(false)
    }
  }

  const handleBatchCheckPlatform = async () => {
    if (!activePlatMeta || accounts.length === 0) return
    setBatchCheckBusy(true)
    try {
      let okCnt = 0
      for (const a of accounts) {
        try {
          const r = await api.post<{ ok?: boolean; logged_in?: boolean }>(
            `/api/platforms/${encodeURIComponent(activePlatMeta.platform_id)}/check_account`,
            { account_id: a.account_id },
            undefined,
            25000,
          )
          const ok = typeof r.logged_in === 'boolean' ? r.logged_in : Boolean(r.ok)
          if (ok) okCnt += 1
        } catch {}
      }
      if (okCnt === accounts.length) {
        toast.success(`${activePlatMeta.name} 全部 ${accounts.length} 个账号登录态有效`, { title: '批量体检通过' })
      } else {
        toast.warn(`${activePlatMeta.name}：${okCnt}/${accounts.length} 个账号登录有效，其余需更新 Cookie`, {
          title: '批量体检完成',
        })
      }
      refresh()
    } finally {
      setBatchCheckBusy(false)
    }
  }

  const toggleDrawer = (target: 'qr' | 'xhs_qr' | 'cookie') => {
    if (!canAdd && target !== 'xhs_qr') {
      toast.warn(`当前托管账号已达上限 (${allAccounts.length} / ${maxAccounts} 个)，请升级会员或清理闲置账号。`, {
        title: '配额已满',
      })
      return
    }
    if (target === 'cookie') {
      if (platformFilter !== 'all') setImportPlatform(platformFilter)
      if (!showCookieDrawer) {
        setCookieStep('platform')
        setOkMsg(null)
        setLastImported(null)
        setPostCheckRes(null)
        setErr(null)
      }
      setDrawer(showCookieDrawer ? 'closed' : 'cookie')
    } else if (target === 'xhs_qr') {
      setDrawer(drawer === 'xhs_qr' ? 'closed' : 'xhs_qr')
    } else {
      setDrawer(showDouyinQrDrawer ? 'closed' : 'qr')
    }
  }

  const currentTitle =
    platformFilter === 'all'
      ? '全平台托管账号'
      : `${activePlatMeta?.icon || ''} ${activePlatMeta?.name || platformFilter} 托管账号`

  const body = (
    <Stack gap={16}>
      {/* 仅在「全部平台」总览根路由展示各平台快捷入口卡片条；进入左侧具体平台子 Tab 后直接专注该平台登录与账号 */}
      {platformFilter === 'all' && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            flexWrap: 'wrap',
            padding: '10px 12px',
            borderRadius: 12,
            background: 'var(--bg2)',
            border: '1px solid var(--line)',
          }}
        >
          <span className="muted" style={{ fontSize: 12, marginRight: 4 }}>快速进入对应平台登录：</span>
          {platforms.map((pl) => {
            const cnt = allAccounts.filter(
              (a) => (String((a as { platform?: string }).platform || 'douyin').toLowerCase()) === pl.platform_id,
            ).length
            return (
              <Button
                key={pl.platform_id}
                size="sm"
                kind="ghost"
                onClick={() => selectPlatformTab(pl.platform_id)}
              >
                {pl.icon} {pl.name} ({cnt}) →
              </Button>
            )
          })}
        </div>
      )}

      {/* ==================== 2. 当前平台子 Tab 工具条 ==================== */}
      <div className="acct-toolbar">
        <div className="acct-toolbar-left">
          <div className="acct-toolbar-title">
            {currentTitle} · 共 <strong>{accounts.length}</strong> 个账号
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
              总配额 {isAdmin ? '无限制' : `${allAccounts.length} / ${maxAccounts}`}
            </span>
          </div>
        </div>

        <div className="acct-toolbar-right">
          {/* 抖音扫码登录：仅在「全部平台」或「抖音」子 Tab 展示 */}
          {(platformFilter === 'all' || isDouyinTab) && (
            <Button
              size="sm"
              kind={showDouyinQrDrawer ? 'primary' : 'default'}
              disabled={!canAdd}
              title={canAdd ? '抖音 APP 扫码新增抖音托管账号' : '已达账号托管配额上限'}
              onClick={() => toggleDrawer('qr')}
            >
              📱 抖音扫码新增
            </Button>
          )}

          {/* 小红书协议扫码 & 体检：在「小红书」子 Tab 展示 */}
          {isXhsTab && (
            <Button
              size="sm"
              kind={showXhsLoginPanel ? 'primary' : 'default'}
              onClick={() => toggleDrawer('xhs_qr')}
            >
              🔐 {showXhsLoginPanel ? '收起协议扫码与体检' : '小红书协议扫码 / 体检'}
            </Button>
          )}

          {/* 其他平台批量检测登录态 */}
          {isOtherPlatTab && accounts.length > 0 && activePlatMeta?.status !== 'planned' && (
            <Button
              size="sm"
              kind="default"
              busy={batchCheckBusy}
              onClick={() => void handleBatchCheckPlatform()}
            >
              🩺 批量检测登录态
            </Button>
          )}

          <Button
            size="sm"
            kind={showCookieDrawer ? 'primary' : 'default'}
            disabled={!canAdd}
            title={canAdd ? '粘贴浏览器 Cookie 快速导入账号' : '已达账号托管配额上限'}
            onClick={() => toggleDrawer('cookie')}
          >
            📋 导入{activePlatMeta ? ` ${activePlatMeta.name} ` : ' '}Cookie
          </Button>

          <Button size="sm" kind="ghost" busy={q.loading} onClick={refresh}>
            🔄 {t('acc.btn.refresh')}
          </Button>

          {/* 同步任务仅与抖音后台采集相关 */}
          {(platformFilter === 'all' || isDouyinTab) && (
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
          )}
        </div>
      </div>

      {/* 平台子页紧凑 3 阶段引导状态条（① 选择登录方式 → ② 绑定有效账号 → ③ 登录态体检通过） */}
      {platformFilter !== 'all' && (
        <div className="simple-kpi-strip" role="status" aria-label="账号绑定阶段进度">
          <div className="simple-kpi-items" style={{ gap: 10 }}>
            <Badge tone={drawer !== 'closed' || accounts.length > 0 ? 'ok' : 'info'}>
              {drawer !== 'closed' || accounts.length > 0 ? '✓ ① 选择登录方式' : '① 选择登录方式'}
            </Badge>
            <span className="muted" aria-hidden="true">→</span>
            <Badge tone={accounts.length > 0 ? 'ok' : 'neutral'}>
              {accounts.length > 0 ? `✓ ② 已绑定 ${accounts.length} 个账号` : '② 绑定有效账号'}
            </Badge>
            <span className="muted" aria-hidden="true">→</span>
            <Badge tone={usableCount > 0 && needRenewCount === 0 ? 'ok' : usableCount > 0 ? 'warn' : 'neutral'}>
              {usableCount > 0 && needRenewCount === 0
                ? '✓ ③ 登录态体检通过'
                : usableCount > 0
                  ? `③ 登录态有效 ${usableCount}/${accounts.length}`
                  : '③ 登录态体检通过'}
            </Badge>
          </div>
          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
            {accounts.length === 0 ? (
              <Button
                size="sm"
                kind="ghost"
                disabled={!canAdd && !isXhsTab}
                onClick={() => toggleDrawer(isDouyinTab ? 'qr' : isXhsTab ? 'xhs_qr' : 'cookie')}
              >
                {isDouyinTab ? '立即扫码绑定 →' : isXhsTab ? '打开协议扫码 →' : '立即导入 Cookie →'}
              </Button>
            ) : isOtherPlatTab && activePlatMeta?.status !== 'planned' ? (
              <Button size="sm" kind="ghost" busy={batchCheckBusy} onClick={() => void handleBatchCheckPlatform()}>
                🩺 复检登录态
              </Button>
            ) : usableCount > 0 && needRenewCount === 0 ? (
              <span className="muted" style={{ fontSize: 12 }}>当前平台账号已就绪</span>
            ) : null}
          </div>
        </div>
      )}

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
                  当前多平台托管已达上限 ({allAccounts.length} / {maxAccounts} 个)
                </div>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4 }}>
                  当前会员等级最多允许托管 {maxAccounts} 个账号。如需托管更多矩阵账号，请升级会员等级或删除闲置账号。
                </div>
              </div>
            </div>
            <Link to="/user/vip" className="btn btn-secondary" style={{ fontSize: 13, textDecoration: 'none', whiteSpace: 'nowrap' }}>
              查看会员特权
            </Link>
          </div>
        </Card>
      )}

      {/* ==================== 3. 平台专属登录抽屉 / 体检区 ==================== */}

      {/* 3a. 抖音 APP 扫码登录抽屉 */}
      {showDouyinQrDrawer && (
        <div className="acct-drawer">
          <div className="acct-drawer-hd">
            <span>📱 抖音 APP 扫码新增托管账号</span>
            <Button size="sm" kind="ghost" onClick={() => setDrawer('closed')}>
              收起 ✕
            </Button>
          </div>
          <QrLogin
            onImported={() => {
              toast.success('抖音扫码登录成功，已自动加入「托管账号 → 抖音」！', { title: '扫码成功' })
              refresh()
            }}
          />
        </div>
      )}

      {/* 3b. 小红书协议扫码登录 & 协议引擎体检（专属收口在「托管账号 → 小红书」子 Tab） */}
      {showXhsLoginPanel && (
        <XhsAccountLoginPanel
          xhsAccounts={accounts}
          onImported={() => {
            refresh()
          }}
          onOpenCookieImport={() => {
            setImportPlatform('xiaohongshu')
            setCookieStep('platform')
            setOkMsg(null)
            setLastImported(null)
            setPostCheckRes(null)
            setDrawer('cookie')
          }}
        />
      )}

      {/* 3c. B站 / 快手 / 视频号等平台凭据说明条 */}
      {isOtherPlatTab && activePlatMeta && (
        <div
          style={{
            padding: '10px 14px',
            borderRadius: 10,
            background: 'var(--bg2)',
            border: '1px solid var(--line)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 8,
            fontSize: 12.5,
          }}
        >
          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
            <strong>{activePlatMeta.icon} {activePlatMeta.name} 登录凭据规范：</strong>
            {activePlatMeta.required_cookies && activePlatMeta.required_cookies.length > 0 ? (
              <>
                <span className="muted">必填键</span>
                {activePlatMeta.required_cookies.map((ck) => (
                  <Mono key={ck}>{ck}</Mono>
                ))}
              </>
            ) : (
              <span className="muted">粘贴浏览器完整 Cookie 串即可完成加密托管</span>
            )}
          </div>
          {activePlatMeta.status === 'planned' && (
            <Badge tone="neutral">扩展槽已就绪 · 支持提前托管 Cookie</Badge>
          )}
        </div>
      )}

      {/* 3d. 通用多平台 Cookie 导入抽屉（4 步向导：顺序操作 + 自定义操作双模） */}
      {showCookieDrawer && (
        <Card
          title={`导入${importPlatMeta ? ` ${importPlatMeta.name} ` : ''}账号 Cookie (按平台与租户严格隔离)`}
          subtitle="粘贴浏览器导出的 Cookie 请求头 / cURL / JSON 字符串，系统自动识别关键物料并加密建号。"
          actions={
            <Button size="sm" kind="ghost" onClick={() => setDrawer('closed')}>
              收起 ✕
            </Button>
          }
        >
          <div className="wiz-shell">
            <StepWizardBar
              flowKey={cookieFlowKey}
              title={`${importPlatMeta?.name || importPlatform} Cookie 导入 · 4 步向导`}
              compact
              steps={cookieWizardSteps}
              activeId={cookieStep}
              onChange={setCookieStep}
            />

            {err && <ErrorBox error={err} onRetry={() => setErr(null)} />}

            {/* ==================== Step 1: 确认平台与账号配额 ==================== */}
            {cookieStep === 'platform' && (
              <div className="wiz-panel-stage">
                <StepStageBanner
                  stepNumber={1}
                  title="确认平台与账号配额"
                  subtitle="核对目标托管平台、当前租户剩余账号配额以及该平台所需的核心 Cookie 键名"
                  actions={
                    <Badge tone={canAdd ? 'ok' : 'bad'}>
                      配额 {isAdmin ? '无限制' : `${allAccounts.length}/${maxAccounts}`}
                    </Badge>
                  }
                />

                <Field label="所属平台" hint="账号严格按所属平台与当前租户双重隔离，跨平台绝不串用凭据">
                  <select
                    className="input"
                    value={importPlatform}
                    onChange={(e) => {
                      setImportPlatform(e.target.value)
                      setOkMsg(null)
                      setLastImported(null)
                      setPostCheckRes(null)
                    }}
                    disabled={busy || platformFilter !== 'all'}
                  >
                    {platforms.map((pl) => (
                      <option key={pl.platform_id} value={pl.platform_id}>
                        {pl.icon} {pl.name} ({pl.platform_id})
                        {pl.status === 'planned' ? ' · 扩展槽' : ''}
                      </option>
                    ))}
                  </select>
                </Field>

                <div
                  style={{
                    padding: '12px 14px',
                    borderRadius: 10,
                    background: 'var(--bg2)',
                    border: '1px solid var(--line)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                    fontSize: 12.5,
                  }}
                >
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <strong>{importPlatMeta?.icon || '🌐'} {importPlatMeta?.name || importPlatform} 关键 Cookie 规范：</strong>
                    {importPlatform === 'douyin' ? (
                      <>
                        <Mono>sessionid</Mono>
                        <Mono>UIFID</Mono>
                        <span className="muted">（必填）；</span>
                        <Mono>webid</Mono>
                        <Mono>msToken</Mono>
                        <span className="muted">（可选/自动补齐）</span>
                      </>
                    ) : importPlatMeta?.required_cookies && importPlatMeta.required_cookies.length > 0 ? (
                      importPlatMeta.required_cookies.map((ck) => <Mono key={ck}>{ck}</Mono>)
                    ) : (
                      <span className="muted">支持粘贴浏览器完整 Cookie 请求头、k=v; 串或 JSON</span>
                    )}
                  </div>
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone={canAdd ? 'ok' : 'bad'}>
                      {canAdd ? '✓ 当前账号配额可用' : '✗ 已达托管账号上限'}
                    </Badge>
                    <span className="muted">
                      {isAdmin
                        ? '管理员账号不限托管数量'
                        : `当前已托管 ${allAccounts.length} / ${maxAccounts} 个账号`}
                    </span>
                  </div>
                </div>
              </div>
            )}

            {/* ==================== Step 2: 粘贴并校验凭据 Cookie ==================== */}
            {cookieStep === 'cookie' && (
              <div className="wiz-panel-stage">
                <StepStageBanner
                  stepNumber={2}
                  title="粘贴并校验凭据 Cookie"
                  subtitle="系统在本地实时解析提取关键字段，校验必填键齐全后即可进入备注配置或直接入库"
                  actions={
                    <Badge tone={cookieStepDone ? 'ok' : detectedKeys ? 'warn' : 'neutral'}>
                      {cookieStepDone
                        ? `已通过 (${detectedKeys?.ok ? detectedKeys.count : 0} 项)`
                        : detectedKeys?.ok
                          ? '存在缺失必填键'
                          : detectedKeys
                            ? '格式解析失败'
                            : '等待粘贴'}
                    </Badge>
                  }
                />

                <Field
                  label="Cookie 文本"
                  hint={
                    importPlatMeta?.required_cookies?.length
                      ? `该平台关键 Cookie: ${importPlatMeta.required_cookies.join(', ')}（支持 Cookie: 请求头、k=v; 串或 JSON）`
                      : '支持完整的 Cookie: 开头字符串、k=v; 分隔串或 JSON'
                  }
                >
                  <Textarea
                    value={cookieText}
                    onChange={setCookieText}
                    placeholder={
                      importPlatform === 'douyin'
                        ? '粘贴包含 sessionid, UIFID, webid 的完整抖音 Cookie 串...'
                        : importPlatform === 'xiaohongshu'
                          ? '粘贴包含 web_session, a1 的完整小红书 Cookie 串...'
                          : `粘贴 ${importPlatMeta?.name || importPlatform} 浏览器导出的 Cookie 串...`
                    }
                    rows={5}
                    disabled={busy}
                  />
                </Field>

                {detectedKeys && !detectedKeys.ok && (
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="bad">✗ 解析失败：{detectedKeys.error}</Badge>
                  </div>
                )}

                {detectedKeys && detectedKeys.ok && (
                  <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                    <span className="muted hint">已识别 {detectedKeys.count} 项 Cookie:</span>
                    {importPlatform === 'douyin' ? (
                      <>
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
                      </>
                    ) : (importPlatMeta?.required_cookies ?? []).length > 0 ? (
                      (importPlatMeta?.required_cookies ?? []).map((rk) => {
                        const missing = detectedKeys.missingReq?.includes(rk)
                        return (
                          <Badge key={rk} tone={missing ? 'warn' : 'ok'}>
                            {rk}: {missing ? '✗ 缺失' : '✓ 存在'}
                          </Badge>
                        )
                      })
                    ) : (
                      <Badge tone="ok">✓ 格式合法，可继续入库</Badge>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* ==================== Step 3: 配置备注、角色与代理（可选） ==================== */}
            {cookieStep === 'meta' && (
              <div className="wiz-panel-stage">
                <StepStageBanner
                  stepNumber={3}
                  title="配置备注、角色与代理（可选）"
                  subtitle="按需填写账号备注、矩阵分组、角色定位、独立代理 IP 及导入说明；留空将使用默认配置"
                />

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
                      <option value="monitor">📡 监控采集号 (参与均摊调度)</option>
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

                <Field label="导入备注说明 (可选)">
                  <Input
                    value={note}
                    onChange={setNote}
                    placeholder="默认：Cookie 导入"
                    disabled={busy}
                  />
                </Field>
              </div>
            )}

            {/* ==================== Step 4: 确认入库与登录态体检 ==================== */}
            {cookieStep === 'commit' && (
              <div className="wiz-panel-stage">
                <StepStageBanner
                  stepNumber={4}
                  title="确认入库与登录态体检"
                  subtitle="核对下方导入摘要并提交加密建号，入库后可直接一键验证该账号登录态是否有效"
                />

                {/* 自定义模式前置未就绪提醒 */}
                {!okMsg && (!canAdd || !cookieStepDone) && (
                  <div className="simple-guide-box" role="status">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">⚠️</span>
                      <div>
                        <strong className="simple-guide-title">
                          {!canAdd
                            ? '托管账号配额已满，暂无法入库'
                            : !detectedKeys?.ok
                              ? `${cookieFlowMode === 'custom' ? '自定义模式前置提醒：' : ''}尚未粘贴可解析的有效 Cookie`
                              : '检测到该平台部分推荐必填 Cookie 缺失'}
                        </strong>
                        <div>
                          {!canAdd
                            ? `当前已用 ${allAccounts.length}/${maxAccounts}，请先删除闲置账号或升级会员。`
                            : !detectedKeys?.ok
                              ? '入库按钮需先在第 2 步粘贴并成功解析 Cookie 后启用。'
                              : '建议先回到第 2 步补齐缺失键，或在确认 Cookie 有效时直接提交入库。'}
                        </div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button
                        size="sm"
                        kind="default"
                        onClick={() => setCookieStep(!canAdd ? 'platform' : 'cookie')}
                      >
                        {!canAdd ? '← 查看第 1 步配额' : '← 前往第 2 步粘贴 Cookie'}
                      </Button>
                    </div>
                  </div>
                )}

                {/* 导入摘要清单 */}
                {!okMsg && (
                  <div
                    style={{
                      padding: '14px',
                      borderRadius: 10,
                      border: '1px solid var(--line)',
                      background: 'var(--bg2)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                      fontSize: 13,
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">目标平台</span>
                      <strong>
                        {importPlatMeta?.icon || '🌐'} {importPlatMeta?.name || importPlatform} ({importPlatform})
                      </strong>
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">Cookie 校验</span>
                      <Badge tone={cookieStepDone ? 'ok' : detectedKeys?.ok ? 'warn' : 'bad'}>
                        {detectedKeys?.ok
                          ? `已识别 ${detectedKeys.count} 项${cookieStepDone ? ' · 必填键完整 ✓' : ' · 存在缺失键'}`
                          : '尚未提供有效 Cookie'}
                      </Badge>
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">账号备注 / 矩阵分组</span>
                      <span>
                        <strong>{label.trim() || '自动生成默认备注'}</strong> · {groupName.trim() || '默认矩阵分组'}
                      </span>
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">角色定位 / 代理 IP</span>
                      <span>
                        {ROLE_LABELS[roleTag] || roleTag} · {proxyUrl.trim() || '直连本机'}
                      </span>
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">导入说明</span>
                      <span>{note.trim() || 'Cookie 导入'}</span>
                    </div>
                  </div>
                )}

                {/* 主导入按钮 */}
                {!okMsg ? (
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Button
                      kind="primary"
                      busy={busy}
                      disabled={!canAdd || !cookieText.trim() || !detectedKeys?.ok || busy}
                      title={!canAdd ? '已达账号托管配额上限' : !detectedKeys?.ok ? '请先在第 2 步粘贴有效 Cookie' : undefined}
                      onClick={() => void handleImport()}
                    >
                      导入并保存{importPlatMeta ? ` ${importPlatMeta.name} ` : ''}账号
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => setCookieStep('meta')}>
                      修改备注/代理
                    </Button>
                  </div>
                ) : (
                  <div
                    style={{
                      padding: '14px',
                      borderRadius: 10,
                      border: '1px solid color-mix(in srgb, var(--ok, #16a34a) 35%, var(--line))',
                      background: 'color-mix(in srgb, var(--ok, #16a34a) 6%, var(--bg2))',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 10,
                    }}
                  >
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Badge tone="ok">✓ {okMsg}</Badge>
                      {lastImported?.accountId && <Mono>{lastImported.accountId}</Mono>}
                    </div>

                    {postCheckRes && (
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <Badge tone={postCheckRes.ok ? 'ok' : 'warn'}>
                          {postCheckRes.ok ? '✓ 登录态体检通过' : '⚠ 登录态需检查'}
                        </Badge>
                        <span className="muted" style={{ fontSize: 12.5 }}>{postCheckRes.msg}</span>
                      </div>
                    )}

                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      {lastImported?.accountId && importPlatMeta?.status !== 'planned' && (
                        <Button
                          size="sm"
                          kind="primary"
                          busy={postCheckBusy}
                          onClick={() => void handleCheckImportedAccount()}
                        >
                          🩺 立即检测该账号登录态
                        </Button>
                      )}
                      {canAdd && (
                        <Button
                          size="sm"
                          kind="default"
                          onClick={() => {
                            setOkMsg(null)
                            setLastImported(null)
                            setPostCheckRes(null)
                            setCookieStep('cookie')
                          }}
                        >
                          ➕ 继续导入下一个
                        </Button>
                      )}
                      <Button size="sm" kind="ghost" onClick={() => setDrawer('closed')}>
                        完成并收起
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}

            <StepWizardFooter
              flowKey={cookieFlowKey}
              steps={cookieWizardSteps}
              activeId={cookieStep}
              onChange={setCookieStep}
              pendingHint={
                cookieStep === 'platform'
                  ? (canAdd ? '确认目标平台后点击下一步' : '当前已达账号托管配额上限')
                  : cookieStep === 'cookie'
                    ? '请粘贴完整的 Cookie 文本并确保必填字段全部识别通过'
                    : cookieStep === 'meta'
                      ? '本步为可选配置，可直接进入第 4 步确认入库'
                      : (okMsg ? '账号已导入成功，可立即体验登录态检测' : '核对清单后点击「导入并保存」提交建号')
              }
              readyHint={
                cookieStep === 'platform'
                  ? `已确认「${importPlatMeta?.name || importPlatform}」且配额可用，可前往粘贴 Cookie`
                  : cookieStep === 'cookie'
                    ? '必填 Cookie 字段已校验通过，可进入备注配置或直接确认入库'
                    : cookieStep === 'meta'
                      ? '账号元信息已就绪，可前往第 4 步确认入库'
                      : '账号已完成加密入库，可立即检测登录态或收起抽屉'
              }
              finishAction={
                okMsg ? (
                  <Button size="sm" kind="primary" onClick={() => setDrawer('closed')}>
                    完成并收起
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    kind="primary"
                    busy={busy}
                    disabled={!canAdd || !cookieText.trim() || !detectedKeys?.ok || busy}
                    onClick={() => void handleImport()}
                  >
                    导入并保存{importPlatMeta ? ` ${importPlatMeta.name} ` : ''}账号
                  </Button>
                )
              }
            />
          </div>
        </Card>
      )}

      {/* ==================== 4. 主视图：当前平台子 Tab 的托管账号卡片 OR 同步任务 ==================== */}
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
                  <div style={{ textAlign: 'center', padding: '24px 12px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
                    <div className="muted hint">
                      {platformFilter === 'all'
                        ? '暂无任何已托管平台账号，请点击上方对应平台子 Tab 进行扫码登录或导入 Cookie'
                        : `当前「${activePlatMeta?.name || platformFilter}」子 Tab 暂无托管账号，可通过下方按钮完成登录绑定`}
                    </div>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', justifyContent: 'center' }}>
                      {(platformFilter === 'all' || isDouyinTab) && (
                        <Button size="sm" kind="primary" disabled={!canAdd} onClick={() => toggleDrawer('qr')}>
                          📱 抖音扫码新增
                        </Button>
                      )}
                      {isXhsTab && (
                        <Button size="sm" kind="primary" onClick={() => setDrawer('xhs_qr')}>
                          🔐 小红书协议扫码登录
                        </Button>
                      )}
                      <Button size="sm" kind={isOtherPlatTab ? 'primary' : 'default'} disabled={!canAdd} onClick={() => toggleDrawer('cookie')}>
                        📋 导入{activePlatMeta ? ` ${activePlatMeta.name} ` : ' '}Cookie
                      </Button>
                    </div>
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
                  暂无托管账号，请先切换到「账号卡片」绑定账号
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
      title="多平台托管账号中心"
      desc="所有平台（抖音 / 小红书 / B站 / 快手 / 视频号）的账号扫码登录、Cookie 导入与登录态体检统一归口于此，按租户与平台双重加密隔离。"
      actions={<Badge tone="neutral">{t('acc.count', { n: accounts.length })}</Badge>}
    >
      {body}
    </Page>
  )
}
