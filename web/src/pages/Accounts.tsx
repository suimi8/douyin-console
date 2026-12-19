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
import { usePageActive } from '../app/PageActivityContext'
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

const ROLE_LABEL_KEYS: Record<string, string> = {
  monitor: 'acctOps.accts.roleMonitor',
  master: 'acctOps.accts.roleMaster',
  commenter: 'acctOps.accts.roleCommenter',
  service: 'acctOps.accts.roleService',
}

export default function Accounts(props?: { embedded?: boolean }) {
  const lang = useLang()
  const embedded = Boolean(props?.embedded)
  const { reload: reloadAccounts } = useAccount()
  const { platforms, getPlatformMeta } = usePlatform()
  const loc = useLocation()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const pageActive = usePageActive()
  const q = useQuery<AccountsResp>(() => api.get<AccountsResp>('/api/accounts'), [])

  // 视图切换：账号卡片 | 同步任务（仅抖音/全部平台显示同步任务）
  const [view, setView] = useState<'cards' | 'tasks'>('cards')

  // 从左侧子 Tab 路由 /user/accounts/<platform_id> 提取当前所属平台（兼容旧 ?platform= 参数）；
  // 页面不可见时保留上次激活的 platformFilter，防止切到其它带 ?platform= 路由时污染保活状态。
  const derivedPlatformFilter = useMemo(() => {
    const pathPlat = loc.pathname.startsWith('/user/accounts/')
      ? decodeURIComponent(loc.pathname.slice('/user/accounts/'.length).split('/')[0] || '').trim().toLowerCase()
      : ''
    const queryPlat = (searchParams.get('platform') || '').trim().toLowerCase()
    return pathPlat || queryPlat || 'all'
  }, [loc.pathname, searchParams])

  const [platformFilter, setPlatformFilter] = useState<string>(derivedPlatformFilter)
  useEffect(() => {
    if (!pageActive) return
    setPlatformFilter(derivedPlatformFilter)
  }, [pageActive, derivedPlatformFilter])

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
    if (!pageActive) return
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
  }, [pageActive, platformFilter])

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

  // 自动补齐历史已绑定但缺少昵称/个人简介/头像的账号，每个账号本会话仅静默触发一次
  const autoProfileTriedRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    if (!pageActive) return
    const missingProfile = allAccounts.filter(
      (a) =>
        a.enabled !== false &&
        a.material?.usable === true &&
        !(a.profile?.nickname && a.profile?.signature && a.profile?.avatar_url) &&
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
  }, [pageActive, allAccounts])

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
        title: t('acctOps.accts.step1Title'),
        desc: `${importPlatMeta?.name || importPlatform} · ${isAdmin ? t('acctOps.accts.unlimitedQuota') : t('acctOps.accts.usedQuota', { used: allAccounts.length, max: maxAccounts })}`,
        done: Boolean(importPlatform) && canAdd,
        badge: isAdmin ? t('acctOps.pc.unlimited') : `${allAccounts.length}/${maxAccounts}`,
      },
      {
        id: 'cookie',
        title: t('acctOps.accts.step2Title'),
        desc:
          importPlatform === 'douyin'
            ? t('acctOps.accts.needDyKeys')
            : importPlatMeta?.required_cookies?.length
              ? t('acctOps.accts.needPlatKeys', { keys: importPlatMeta.required_cookies.join(', ') })
              : t('acctOps.accts.pasteFullCookie'),
        done: cookieStepDone,
        badge: detectedKeys?.ok
          ? cookieStepDone
            ? t('acctOps.accts.keysCountOk', { n: detectedKeys.count })
            : t('acctOps.accts.missingReqKey')
          : detectedKeys
            ? t('acctOps.accts.parseFail')
            : t('acctOps.accts.waitPaste'),
      },
      {
        id: 'meta',
        title: t('acctOps.accts.step3Title'),
        desc: t('acctOps.accts.step3Desc'),
        optional: true,
        done: Boolean(label.trim() || groupName.trim() || roleTag),
        badge: label.trim() ? label.trim() : t('acctOps.xhs.badgeOptional'),
      },
      {
        id: 'commit',
        title: t('acctOps.accts.step4Title'),
        desc: t('acctOps.accts.step4Desc'),
        done: Boolean(okMsg),
        unlocked: Boolean(importPlatform) && canAdd && cookieStepDone,
        lockReason: !canAdd
          ? t('acctOps.accts.quotaFullLock', { used: allAccounts.length, max: maxAccounts })
          : t('acctOps.accts.needStep2Lock'),
        badge: okMsg ? t('acctOps.accts.badgeSavedOk') : detectedKeys?.ok ? t('acctOps.xhs.badgeReadySave') : t('acctOps.accts.badgeWaitCheck'),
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
      lang,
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
        note: note.trim() || t('acctOps.accts.defaultNote'),
        group_name: groupName.trim() || t('acctOps.acard.defaultGroup'),
        proxy_url: proxyUrl.trim() ? proxyUrl.trim() : null,
        role_tags: [roleTag],
      })
      const createdId = r.account?.account_id ?? ''
      const msg = t('acc.added', { id: createdId })
      setOkMsg(msg)
      setLastImported(createdId ? { accountId: createdId, platform: targetPlat } : null)
      toast.success(msg, { title: t('acctOps.accts.importOkTitle', { platform: importPlatMeta?.name || targetPlat }) })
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
          ? t('acctOps.accts.loginValid', { nick: r.nickname ? ` · ${r.nickname}` : '', uid: r.uid ? ` · uid=${r.uid}` : '' })
          : (r.hint || r.error || t('acctOps.accts.loginFailedCode', { code: String(r.status_code ?? '?') }))
        setPostCheckRes({ ok, msg })
        if (ok) toast.success(msg, { title: t('acctOps.accts.loginOkTitle') })
        else toast.warn(msg, { title: t('acctOps.accts.loginWarnTitle') })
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
          ? t('acctOps.accts.loginValid', { nick: nick ? ` · ${nick}` : '', uid: '' })
          : (r.message || r.hint || r.error || t('acctOps.accts.loginExpired'))
        setPostCheckRes({ ok, msg })
        if (ok) toast.success(msg, { title: t('acctOps.accts.loginOkTitle') })
        else toast.warn(msg, { title: t('acctOps.accts.loginWarnTitle') })
      }
      refresh()
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e)
      setPostCheckRes({ ok: false, msg })
      toast.warn(msg, { title: t('acctOps.accts.checkReqFail') })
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
        toast.success(t('acctOps.accts.batchAllOk', { platform: activePlatMeta.name, n: accounts.length }), { title: t('acctOps.accts.batchOkTitle') })
      } else {
        toast.warn(t('acctOps.accts.batchPartial', { platform: activePlatMeta.name, ok: okCnt, total: accounts.length }), {
          title: t('acctOps.accts.batchDoneTitle'),
        })
      }
      refresh()
    } finally {
      setBatchCheckBusy(false)
    }
  }

  const toggleDrawer = (target: 'qr' | 'xhs_qr' | 'cookie') => {
    if (!canAdd && target !== 'xhs_qr') {
      toast.warn(t('acctOps.accts.quotaFullToast', { used: allAccounts.length, max: maxAccounts }), {
        title: t('acctOps.accts.quotaFullTitle'),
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
      ? t('acctOps.accts.allPlatTitle')
      : t('acctOps.accts.platManagedTitle', { icon: activePlatMeta?.icon || '', name: activePlatMeta?.name || platformFilter })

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
          <span className="muted" style={{ fontSize: 12, marginRight: 4 }}>{t('acctOps.accts.quickPlatformLabel')}</span>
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
            {t('acctOps.accts.titleWithCount', { title: currentTitle, n: accounts.length })}
          </div>
          <div className="acct-summary-strip">
            <span className="acct-summary-pill is-ok">{t('acctOps.accts.pillValid', { n: usableCount })}</span>
            {needRenewCount > 0 && (
              <span className="acct-summary-pill is-warn">{t('acctOps.accts.pillRenew', { n: needRenewCount })}</span>
            )}
            {disabledCount > 0 && (
              <span className="acct-summary-pill is-muted">{t('acctOps.accts.pillDisabled', { n: disabledCount })}</span>
            )}
            <span className="acct-summary-pill">
              {t('acctOps.accts.totalQuota', { val: isAdmin ? t('acctOps.pc.unlimited') : `${allAccounts.length} / ${maxAccounts}` })}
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
              title={canAdd ? t('acctOps.accts.dyQrAddTitle') : t('acctOps.accts.quotaLimitTitle')}
              onClick={() => toggleDrawer('qr')}
            >
              {t('acctOps.accts.dyQrAddBtn')}
            </Button>
          )}

          {/* 小红书协议扫码 & 体检：在「小红书」子 Tab 展示 */}
          {isXhsTab && (
            <Button
              size="sm"
              kind={showXhsLoginPanel ? 'primary' : 'default'}
              onClick={() => toggleDrawer('xhs_qr')}
            >
              🔐 {showXhsLoginPanel ? t('acctOps.accts.xhsCollapseBtn') : t('acctOps.accts.xhsOpenBtn')}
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
              {t('acctOps.accts.batchCheckBtn')}
            </Button>
          )}

          <Button
            size="sm"
            kind={showCookieDrawer ? 'primary' : 'default'}
            disabled={!canAdd}
            title={canAdd ? t('acctOps.accts.importCookieTitle') : t('acctOps.accts.quotaLimitTitle')}
            onClick={() => toggleDrawer('cookie')}
          >
            {t('acctOps.accts.importCookieBtn', { plat: activePlatMeta ? ` ${activePlatMeta.name} ` : ' ' })}
          </Button>

          <Button size="sm" kind="ghost" busy={q.loading} onClick={refresh}>
            🔄 {t('acc.btn.refresh')}
          </Button>

          {/* 同步任务仅与抖音后台采集相关 */}
          {(platformFilter === 'all' || isDouyinTab) && (
            <div className="acct-view-toggle" role="tablist" aria-label={t('acctOps.accts.viewSwitchAria')}>
              <button
                type="button"
                role="tab"
                aria-selected={view === 'cards'}
                className={'acct-view-btn' + (view === 'cards' ? ' on' : '')}
                onClick={() => setView('cards')}
              >
                {t('acctOps.accts.viewCards')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={view === 'tasks'}
                className={'acct-view-btn' + (view === 'tasks' ? ' on' : '')}
                onClick={() => setView('tasks')}
              >
                {t('acctOps.accts.viewTasks')}
              </button>
            </div>
          )}
        </div>
      </div>

      {/* 平台子页紧凑 3 阶段引导状态条（① 选择登录方式 → ② 绑定有效账号 → ③ 登录态体检通过） */}
      {platformFilter !== 'all' && (
        <div className="simple-kpi-strip" role="status" aria-label={t('acctOps.accts.bindProgressAria')}>
          <div className="simple-kpi-items" style={{ gap: 10 }}>
            <Badge tone={drawer !== 'closed' || accounts.length > 0 ? 'ok' : 'info'}>
              {drawer !== 'closed' || accounts.length > 0 ? t('acctOps.accts.kpiStep1Done') : t('acctOps.accts.kpiStep1')}
            </Badge>
            <span className="muted" aria-hidden="true">→</span>
            <Badge tone={accounts.length > 0 ? 'ok' : 'neutral'}>
              {accounts.length > 0 ? t('acctOps.accts.kpiStep2Done', { n: accounts.length }) : t('acctOps.accts.kpiStep2')}
            </Badge>
            <span className="muted" aria-hidden="true">→</span>
            <Badge tone={usableCount > 0 && needRenewCount === 0 ? 'ok' : usableCount > 0 ? 'warn' : 'neutral'}>
              {usableCount > 0 && needRenewCount === 0
                ? t('acctOps.accts.kpiStep3Done')
                : usableCount > 0
                  ? t('acctOps.accts.kpiStep3Partial', { ok: usableCount, total: accounts.length })
                  : t('acctOps.accts.kpiStep3')}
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
                {isDouyinTab ? t('acctOps.accts.ctaQrBind') : isXhsTab ? t('acctOps.accts.ctaXhsQr') : t('acctOps.accts.ctaImportCookie')}
              </Button>
            ) : isOtherPlatTab && activePlatMeta?.status !== 'planned' ? (
              <Button size="sm" kind="ghost" busy={batchCheckBusy} onClick={() => void handleBatchCheckPlatform()}>
                {t('acctOps.accts.recheckSessionBtn')}
              </Button>
            ) : usableCount > 0 && needRenewCount === 0 ? (
              <span className="muted" style={{ fontSize: 12 }}>{t('acctOps.accts.platReadyNote')}</span>
            ) : null}
          </div>
        </div>
      )}

      {q.data?.store_error && (
        <div className="errbox" role="alert">
          <div className="errbox-hd"><strong>{t('acctOps.accts.storeNotWritable')}</strong></div>
          <div className="muted hint">
            {t('acctOps.accts.storeReadErr', { err: q.data.store_error })}
          </div>
        </div>
      )}

      {/* 账号托管配额已达上限提示 */}
      {!canAdd && (
        <Card title={t('acctOps.accts.quotaCardTitle')}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '4px 2px', flexWrap: 'wrap', gap: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
              <span style={{ fontSize: 22 }}>🔒</span>
              <div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)' }}>
                  {t('acctOps.accts.quotaCardHead', { used: allAccounts.length, max: maxAccounts })}
                </div>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4 }}>
                  {t('acctOps.accts.quotaCardDesc', { max: maxAccounts })}
                </div>
              </div>
            </div>
            <Link to="/user/vip" className="btn btn-secondary" style={{ fontSize: 13, textDecoration: 'none', whiteSpace: 'nowrap' }}>
              {t('acctOps.accts.viewVipPerks')}
            </Link>
          </div>
        </Card>
      )}

      {/* ==================== 3. 平台专属登录抽屉 / 体检区 ==================== */}

      {/* 3a. 抖音 APP 扫码登录抽屉 */}
      {showDouyinQrDrawer && (
        <div className="acct-drawer">
          <div className="acct-drawer-hd">
            <span>{t('acctOps.accts.dyQrDrawerTitle')}</span>
            <Button size="sm" kind="ghost" onClick={() => setDrawer('closed')}>
              {t('acctOps.accts.collapseBtn')}
            </Button>
          </div>
          <QrLogin
            onImported={() => {
              toast.success(t('acctOps.accts.dyQrSuccessToast'), { title: t('acctOps.accts.dyQrSuccessTitle') })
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
            <strong>{t('acctOps.accts.credSpecHead', { icon: activePlatMeta.icon, name: activePlatMeta.name })}</strong>
            {activePlatMeta.required_cookies && activePlatMeta.required_cookies.length > 0 ? (
              <>
                <span className="muted">{t('acctOps.accts.requiredKeysLabel')}</span>
                {activePlatMeta.required_cookies.map((ck) => (
                  <Mono key={ck}>{ck}</Mono>
                ))}
              </>
            ) : (
              <span className="muted">{t('acctOps.accts.pasteEncryptHint')}</span>
            )}
          </div>
          {activePlatMeta.status === 'planned' && (
            <Badge tone="neutral">{t('acctOps.accts.extSlotReady')}</Badge>
          )}
        </div>
      )}

      {/* 3d. 通用多平台 Cookie 导入抽屉（4 步向导：顺序操作 + 自定义操作双模） */}
      {showCookieDrawer && (
        <Card
          title={t('acctOps.accts.importCardTitle', { plat: importPlatMeta ? ` ${importPlatMeta.name} ` : ' ' })}
          subtitle={t('acctOps.accts.importCardSub')}
          actions={
            <Button size="sm" kind="ghost" onClick={() => setDrawer('closed')}>
              {t('acctOps.accts.collapseBtn')}
            </Button>
          }
        >
          <div className="wiz-shell">
            <StepWizardBar
              flowKey={cookieFlowKey}
              title={t('acctOps.accts.cookieWizardTitle', { plat: importPlatMeta?.name || importPlatform })}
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
                  title={t('acctOps.accts.step1Title')}
                  subtitle={t('acctOps.accts.step1BannerSub')}
                  actions={
                    <Badge tone={canAdd ? 'ok' : 'bad'}>
                      {t('acctOps.accts.quotaBadge', { val: isAdmin ? t('acctOps.pc.unlimited') : `${allAccounts.length}/${maxAccounts}` })}
                    </Badge>
                  }
                />

                <Field label={t('acctOps.acard.fieldPlatform')} hint={t('acctOps.accts.platFieldHint')}>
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
                        {pl.status === 'planned' ? t('acctOps.accts.extSlotSuffix') : ''}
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
                    <strong>{t('acctOps.accts.keyCookieSpec', { icon: importPlatMeta?.icon || '🌐', name: importPlatMeta?.name || importPlatform })}</strong>
                    {importPlatform === 'douyin' ? (
                      <>
                        <Mono>sessionid</Mono>
                        <Mono>UIFID</Mono>
                        <span className="muted">{t('acctOps.accts.reqSuffix')}</span>
                        <Mono>webid</Mono>
                        <Mono>msToken</Mono>
                        <span className="muted">{t('acctOps.accts.optSuffix')}</span>
                      </>
                    ) : importPlatMeta?.required_cookies && importPlatMeta.required_cookies.length > 0 ? (
                      importPlatMeta.required_cookies.map((ck) => <Mono key={ck}>{ck}</Mono>)
                    ) : (
                      <span className="muted">{t('acctOps.accts.cookieFormatsHint')}</span>
                    )}
                  </div>
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone={canAdd ? 'ok' : 'bad'}>
                      {canAdd ? t('acctOps.accts.quotaAvail') : t('acctOps.accts.quotaExceeded')}
                    </Badge>
                    <span className="muted">
                      {isAdmin
                        ? t('acctOps.accts.adminUnlimitedNote')
                        : t('acctOps.accts.currUsedNote', { used: allAccounts.length, max: maxAccounts })}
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
                  title={t('acctOps.accts.step2Title')}
                  subtitle={t('acctOps.accts.step2BannerSub')}
                  actions={
                    <Badge tone={cookieStepDone ? 'ok' : detectedKeys ? 'warn' : 'neutral'}>
                      {cookieStepDone
                        ? t('acctOps.accts.badgePassed', { n: detectedKeys?.ok ? detectedKeys.count : 0 })
                        : detectedKeys?.ok
                          ? t('acctOps.accts.badgeMissingReq')
                          : detectedKeys
                            ? t('acctOps.accts.badgeParseFail')
                            : t('acctOps.accts.badgeWaitPaste')}
                    </Badge>
                  }
                />

                <Field
                  label={t('acctOps.accts.cookieTextLabel')}
                  hint={
                    importPlatMeta?.required_cookies?.length
                      ? t('acctOps.accts.cookieFieldHintPlat', { keys: importPlatMeta.required_cookies.join(', ') })
                      : t('acctOps.accts.cookieFieldHintGen')
                  }
                >
                  <Textarea
                    value={cookieText}
                    onChange={setCookieText}
                    placeholder={
                      importPlatform === 'douyin'
                        ? t('acctOps.accts.phDouyin')
                        : importPlatform === 'xiaohongshu'
                          ? t('acctOps.accts.phXhs')
                          : t('acctOps.accts.phOther', { plat: importPlatMeta?.name || importPlatform })
                    }
                    rows={5}
                    disabled={busy}
                  />
                </Field>

                {detectedKeys && !detectedKeys.ok && (
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="bad">{t('acctOps.accts.parseFailBadge', { err: detectedKeys.error })}</Badge>
                  </div>
                )}

                {detectedKeys && detectedKeys.ok && (
                  <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                    <span className="muted hint">{t('acctOps.accts.detectedSummary', { n: detectedKeys.count })}</span>
                    {importPlatform === 'douyin' ? (
                      <>
                        <Badge tone={detectedKeys.hasSessionid ? 'ok' : 'bad'}>
                          sessionid: {detectedKeys.hasSessionid ? t('acctOps.accts.keyPresent') : t('acctOps.accts.keyMissing')}
                        </Badge>
                        <Badge tone={detectedKeys.hasUifid ? 'ok' : 'bad'}>
                          UIFID: {detectedKeys.hasUifid ? t('acctOps.accts.keyPresent') : t('acctOps.accts.keyMissing')}
                        </Badge>
                        <Badge tone={detectedKeys.hasWebid ? 'ok' : 'warn'}>
                          webid: {detectedKeys.hasWebid ? t('acctOps.accts.keyPresent') : t('acctOps.accts.autoGen')}
                        </Badge>
                        <Badge tone={detectedKeys.hasMsToken ? 'ok' : 'neutral'}>
                          msToken: {detectedKeys.hasMsToken ? t('acctOps.accts.keyPresent') : t('acctOps.acard.valGlobalCache')}
                        </Badge>
                      </>
                    ) : (importPlatMeta?.required_cookies ?? []).length > 0 ? (
                      (importPlatMeta?.required_cookies ?? []).map((rk) => {
                        const missing = detectedKeys.missingReq?.includes(rk)
                        return (
                          <Badge key={rk} tone={missing ? 'warn' : 'ok'}>
                            {rk}: {missing ? t('acctOps.accts.keyMissing') : t('acctOps.accts.keyPresent')}
                          </Badge>
                        )
                      })
                    ) : (
                      <Badge tone="ok">{t('acctOps.accts.formatOkBadge')}</Badge>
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
                  title={t('acctOps.accts.step3BannerTitle')}
                  subtitle={t('acctOps.accts.step3BannerSub')}
                />

                <div className="form-grid">
                  <Field label={t('acctOps.accts.labelField')}>
                    <Input
                      value={label}
                      onChange={setLabel}
                      placeholder={t('acctOps.accts.labelPh')}
                      disabled={busy}
                    />
                  </Field>
                  <Field label={t('acctOps.acard.editGroupLabel')}>
                    <Input
                      value={groupName}
                      onChange={setGroupName}
                      placeholder={t('acctOps.acard.defaultGroup')}
                      disabled={busy}
                    />
                  </Field>
                  <Field label={t('acctOps.accts.roleField')}>
                    <select
                      className="input"
                      value={roleTag}
                      onChange={(e) => setRoleTag(e.target.value)}
                      disabled={busy}
                    >
                      <option value="monitor">{t('acctOps.accts.roleMonitor')}</option>
                      <option value="master">{t('acctOps.accts.roleMaster')}</option>
                      <option value="commenter">{t('acctOps.accts.roleCommenter')}</option>
                      <option value="service">{t('acctOps.accts.roleService')}</option>
                    </select>
                  </Field>
                  <Field
                    label={t('acctOps.accts.proxyField')}
                    hint={t('acctOps.accts.proxyHint')}
                  >
                    <Input
                      value={proxyUrl}
                      onChange={setProxyUrl}
                      placeholder={t('acctOps.accts.proxyPh')}
                      disabled={busy}
                    />
                  </Field>
                </div>

                <Field label={t('acctOps.accts.noteField')}>
                  <Input
                    value={note}
                    onChange={setNote}
                    placeholder={t('acctOps.accts.notePh')}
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
                  title={t('acctOps.accts.step4Title')}
                  subtitle={t('acctOps.accts.step4BannerSub')}
                />

                {/* 自定义模式前置未就绪提醒 */}
                {!okMsg && (!canAdd || !cookieStepDone) && (
                  <div className="simple-guide-box" role="status">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">⚠️</span>
                      <div>
                        <strong className="simple-guide-title">
                          {!canAdd
                            ? t('acctOps.accts.cannotSaveQuota')
                            : !detectedKeys?.ok
                              ? t('acctOps.accts.noValidCookieYet', { prefix: cookieFlowMode === 'custom' ? t('acctOps.accts.customPrefix') : '' })
                              : t('acctOps.accts.someReqMissing')}
                        </strong>
                        <div>
                          {!canAdd
                            ? t('acctOps.accts.quotaCleanDesc', { used: allAccounts.length, max: maxAccounts })
                            : !detectedKeys?.ok
                              ? t('acctOps.accts.needStep2Desc')
                              : t('acctOps.accts.missingKeyDesc')}
                        </div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button
                        size="sm"
                        kind="default"
                        onClick={() => setCookieStep(!canAdd ? 'platform' : 'cookie')}
                      >
                        {!canAdd ? t('acctOps.accts.backStep1Quota') : t('acctOps.accts.backStep2Paste')}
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
                      <span className="muted">{t('acctOps.accts.sumTargetPlat')}</span>
                      <strong>
                        {importPlatMeta?.icon || '🌐'} {importPlatMeta?.name || importPlatform} ({importPlatform})
                      </strong>
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">{t('acctOps.accts.sumCookieCheck')}</span>
                      <Badge tone={cookieStepDone ? 'ok' : detectedKeys?.ok ? 'warn' : 'bad'}>
                        {detectedKeys?.ok
                          ? t('acctOps.accts.sumDetected', { n: detectedKeys.count, tail: cookieStepDone ? t('acctOps.accts.sumAllKeysOk') : t('acctOps.accts.sumSomeMissing') })
                          : t('acctOps.accts.sumNoCookie')}
                      </Badge>
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">{t('acctOps.accts.sumLabelGroup')}</span>
                      <span>
                        <strong>{label.trim() || t('acctOps.accts.autoDefaultLabel')}</strong> · {groupName.trim() || t('acctOps.acard.defaultGroup')}
                      </span>
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">{t('acctOps.accts.sumRoleProxy')}</span>
                      <span>
                        {ROLE_LABEL_KEYS[roleTag] ? t(ROLE_LABEL_KEYS[roleTag]) : roleTag} · {proxyUrl.trim() || t('acctOps.accts.directShort')}
                      </span>
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <span className="muted">{t('acctOps.accts.sumNote')}</span>
                      <span>{note.trim() || t('acctOps.accts.defaultNote')}</span>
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
                      title={!canAdd ? t('acctOps.accts.quotaLimitTitle') : !detectedKeys?.ok ? t('acctOps.accts.needValidCookieTitle') : undefined}
                      onClick={() => void handleImport()}
                    >
                      {t('acctOps.accts.importAndSaveBtn', { plat: importPlatMeta ? ` ${importPlatMeta.name} ` : ' ' })}
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => setCookieStep('meta')}>
                      {t('acctOps.accts.editMetaBtn')}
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
                          {postCheckRes.ok ? t('acctOps.accts.postCheckOk') : t('acctOps.accts.postCheckWarn')}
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
                          {t('acctOps.accts.checkNowBtn')}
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
                          {t('acctOps.accts.importNextBtn')}
                        </Button>
                      )}
                      <Button size="sm" kind="ghost" onClick={() => setDrawer('closed')}>
                        {t('acctOps.accts.finishCollapseBtn')}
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
                  ? (canAdd ? t('acctOps.accts.guideStep1') : t('acctOps.accts.quotaLimitTitle'))
                  : cookieStep === 'cookie'
                    ? t('acctOps.accts.guideStep2')
                    : cookieStep === 'meta'
                      ? t('acctOps.accts.guideStep3')
                      : (okMsg ? t('acctOps.accts.guideStep4Done') : t('acctOps.accts.guideStep4Idle'))
              }
              readyHint={
                cookieStep === 'platform'
                  ? t('acctOps.accts.readyStep1', { plat: importPlatMeta?.name || importPlatform })
                  : cookieStep === 'cookie'
                    ? t('acctOps.accts.readyStep2')
                    : cookieStep === 'meta'
                      ? t('acctOps.accts.readyStep3')
                      : t('acctOps.accts.readyStep4')
              }
              finishAction={
                okMsg ? (
                  <Button size="sm" kind="primary" onClick={() => setDrawer('closed')}>
                    {t('acctOps.accts.finishCollapseBtn')}
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    kind="primary"
                    busy={busy}
                    disabled={!canAdd || !cookieText.trim() || !detectedKeys?.ok || busy}
                    onClick={() => void handleImport()}
                  >
                    {t('acctOps.accts.importAndSaveBtn', { plat: importPlatMeta ? ` ${importPlatMeta.name} ` : ' ' })}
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
                        ? t('acctOps.accts.emptyAllPlats')
                        : t('acctOps.accts.emptyOnePlat', { plat: activePlatMeta?.name || platformFilter })}
                    </div>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', justifyContent: 'center' }}>
                      {(platformFilter === 'all' || isDouyinTab) && (
                        <Button size="sm" kind="primary" disabled={!canAdd} onClick={() => toggleDrawer('qr')}>
                          {t('acctOps.accts.dyQrAddBtn')}
                        </Button>
                      )}
                      {isXhsTab && (
                        <Button size="sm" kind="primary" onClick={() => setDrawer('xhs_qr')}>
                          {t('acctOps.accts.xhsQrLoginBtn')}
                        </Button>
                      )}
                      <Button size="sm" kind={isOtherPlatTab ? 'primary' : 'default'} disabled={!canAdd} onClick={() => toggleDrawer('cookie')}>
                        {t('acctOps.accts.importCookieBtn', { plat: activePlatMeta ? ` ${activePlatMeta.name} ` : ' ' })}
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
                  {t('acctOps.accts.emptyTasks')}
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
      title={t('acctOps.accts.pageTitle')}
      desc={t('acctOps.accts.pageDesc')}
      actions={<Badge tone="neutral">{t('acc.count', { n: accounts.length })}</Badge>}
    >
      {body}
    </Page>
  )
}
