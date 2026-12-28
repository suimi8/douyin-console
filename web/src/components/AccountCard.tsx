// 账号卡片。
//
// 敏感数据处理约定 (全组件一致):
//   * Cookie 明文只存在于编辑弹窗的受控 state 里, 提交成功/取消/关弹窗立即清空;
//   * 不写 localStorage / sessionStorage / URL, 不打 console;
//   * 后端 Account.public() 本身也不回 cookie 明文, 只给 cookie_count 与
//     material(存在性+长度), 所以"物料"面板天然不含凭据。

import { useState } from 'react'
import SliderVerifyModal from './SliderVerifyModal'
import QrLogin from './QrLogin'
import { ApiError, api, localizeApiError } from '../api'
import { t, useLang } from '../i18n'
import { platformDisplayName, usePlatform } from '../PlatformContext'
import { usePermissions } from '../hooks/usePermissions'
import { toast } from './Toast'
import {
  Badge,
  Button,
  Confirm,
  ErrorBox,
  Field,
  Input,
  Loading,
  Modal,
  Mono,
  Row,
  Stack,
  Textarea,
  Toggle,
  ago,
  fmtTime,
} from './ui'

// ---------------------------------------------------------------- 类型

export interface MaterialReport {
  [k: string]: unknown
}

// R10: /api/accounts 返回里的全局 msToken 供应状态 (只读, 已脱敏)。
export interface MstokenPublic {
  cached?: boolean
  token_len?: number
  obtained_at?: number | null
  source?: string
  expires_at?: number | null
  expires_in?: number | null
  auto_refresher?: {
    task_alive?: boolean
    in_flight?: boolean
    next_run_in?: number | null
    last_run_at?: number | null
    last_ok?: boolean | null
    attempts?: number
    consecutive_fail?: number
    margin_seconds?: number
  }
}

export interface AccountRow {
  account_id: string
  platform?: string
  label?: string
  note?: string
  created_at?: number
  last_used?: number | null
  cookie_count?: number
  material?: MaterialReport
  enabled?: boolean
  is_default?: boolean
  /** F1: 设备指纹绑定 (fp/verifyFp 属设备 ID 非密钥, 后端明文下发)。 */
  fingerprint?: FingerprintBinding
  owner_id?: string
  proxy_url?: string | null
  role_tags?: string[]
  group_name?: string
  daily_quota?: Record<string, number>
  profile?: {
    nickname?: string
    avatar_url?: string
    uid?: string
    sec_uid?: string
    handle?: string
    signature?: string
    follower_count?: number
    following_count?: number
    aweme_count?: number
    favorited_count?: number
    vip_label?: string
    ip_location?: string
    fetched_at?: number
  }
}

export interface FingerprintBinding {
  kind?: string // 'random' | 'custom'
  fp?: string
  verify_fp?: string
  updated_at?: number
}

export interface AccountsResp {
  accounts?: AccountRow[]
  mstoken?: MstokenPublic
  store_path?: string
  /** 非空 = 账号库无法解密/不可写，登录会"成功但存不进去" */
  store_error?: string | null
}

interface AccountResp {
  account?: AccountRow
}

function asItem(v: unknown): { present: boolean | null; len: number | null } | null {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return null
  const o = v as Record<string, unknown>
  return {
    present: typeof o.present === 'boolean' ? o.present : null,
    len: typeof o.len === 'number' ? o.len : null,
  }
}

function missingOf(rep: MaterialReport | undefined): string[] {
  const m = rep?.missing_required ?? rep?.missing_cookies
  return Array.isArray(m) ? m.filter((x): x is string => typeof x === 'string') : []
}

function usableOf(rep: MaterialReport | undefined): boolean | null {
  if (typeof rep?.usable === 'boolean') return rep.usable as boolean
  if (typeof rep?.ready === 'boolean') return rep.ready as boolean
  return null
}

const MATERIAL_META_KEYS = new Set([
  'usable',
  'ready',
  'missing_required',
  'missing_cookies',
  'missing_sign',
  'cookies',
  'sign',
  'platform',
  'platform_status',
  'cookie_count',
  'note',
])

function extractPlatformCookieEntries(
  rep: MaterialReport | undefined,
  requiredKeys: string[] = [],
  optionalKeys: string[] = [],
): { key: string; present: boolean; len: number | null; required: boolean }[] {
  const reqSet = new Set(requiredKeys)
  const entries = new Map<string, { present: boolean; len: number | null; required: boolean }>()

  for (const k of requiredKeys) {
    entries.set(k, { present: false, len: null, required: true })
  }
  for (const k of optionalKeys) {
    if (!entries.has(k)) entries.set(k, { present: false, len: null, required: false })
  }

  if (rep && typeof rep === 'object') {
    const ckMap = rep.cookies
    if (ckMap && typeof ckMap === 'object' && !Array.isArray(ckMap)) {
      for (const [k, v] of Object.entries(ckMap as Record<string, unknown>)) {
        const item = asItem(v)
        const present = item ? item.present === true : Boolean(v)
        const len = item ? item.len : null
        const prev = entries.get(k)
        entries.set(k, {
          present,
          len: len ?? prev?.len ?? null,
          required: prev?.required ?? reqSet.has(k),
        })
      }
    }
    for (const [k, v] of Object.entries(rep)) {
      if (MATERIAL_META_KEYS.has(k)) continue
      const item = asItem(v)
      if (item && item.present !== null) {
        const prev = entries.get(k)
        entries.set(k, {
          present: item.present,
          len: item.len ?? prev?.len ?? null,
          required: prev?.required ?? reqSet.has(k),
        })
      }
    }
  }

  return Array.from(entries.entries()).map(([key, info]) => ({ key, ...info }))
}

/**
 * fp/verifyFp 属设备指纹 ID (非 cookie 凭据), 明文已由后端下发;
 * 页面仍按敏感物料习惯只给「前8后4」掩码展示。
 */
export function maskFp(v?: string): string {
  if (!v) return '—'
  return v.length > 12 ? `${v.slice(0, 8)}…${v.slice(-4)}` : '*'.repeat(v.length)
}

/** 把浏览器 Cookie 头 / JSON 对象串解析成后端要的 {name: value}。 */
export function parseCookieInput(raw: string): Record<string, string> {
  const s = raw.trim()
  if (!s) return {}
  if (s.startsWith('{')) {
    // 允许直接粘贴 cookie_parsed.json 的内容。
    const obj: unknown = JSON.parse(s)
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
      throw new Error(t('acct.cookieJsonShape'))
    }
    const out: Record<string, string> = {}
    for (const [k, v] of Object.entries(obj as Record<string, unknown>)) {
      out[k] = typeof v === 'string' ? v : JSON.stringify(v)
    }
    return out
  }
  const out: Record<string, string> = {}
  for (const seg of s.split(';')) {
    const part = seg.trim()
    if (!part) continue
    const i = part.indexOf('=')
    if (i <= 0) continue
    const k = part.slice(0, i).trim()
    const v = part.slice(i + 1).trim()
    if (k) out[k] = v
  }
  return out
}

// ---------------------------------------------------------------- 卡片

/** R10: 全局 msToken 轮换缓存 + auto_refresher 状态一行 (无明文)。 */
function MstokenCacheRow(props: { mstoken?: MstokenPublic }) {
  const m = props.mstoken
  if (!m) return null
  const ar = m.auto_refresher
  const leftH = typeof m.expires_in === 'number'
    ? Math.max(0, Math.round(m.expires_in / 3600))
    : null
  const cacheText = m.cached
    ? (leftH !== null
        ? t('acct.msTokenCacheLeft', { h: leftH, source: m.source ?? '—' })
        : t('acct.msTokenNoCache'))
    : t('acct.msTokenNoCache')
  return (
    <>
      <div className="kvitem">
        <span className="muted">{t('acct.msTokenCache')}</span>
        <span>{cacheText}</span>
      </div>
      <div className="kvitem">
        <span className="muted">{t('acct.msTokenRotated', { ago: m.obtained_at ? ago(m.obtained_at) : '—' })}</span>
        <span>
          {ar
            ? (ar.task_alive
                ? t('acct.msTokenRefresherOn')
                : t('acct.msTokenRefresherOff'))
            : '—'}
          {(ar?.consecutive_fail ?? 0) > 0 && (
            <Badge tone="warn">
              {' '}
              {t('acct.msTokenRefresherFails', { n: ar?.consecutive_fail ?? 0 })}
            </Badge>
          )}
        </span>
      </div>
      <div className="kvitem">
        <span className="muted">{t('acct.msTokenMaskedHint')}</span>
      </div>
    </>
  )
}

export default function AccountCard(props: {
  account: AccountRow
  onChanged: () => void
  /** 兼容旧调用；默认标记以账号自身的 is_default 为准。 */
  isDefault?: boolean
  /** R10: 全局 msToken 轮换缓存状态 (仅存在性/长度/时间)。 */
  mstoken?: MstokenPublic
}) {
  const a = props.account
  const { isAdmin } = usePermissions()
  useLang()
  const { getPlatformMeta } = usePlatform()
  const platformId = String(a.platform || 'douyin').trim().toLowerCase() || 'douyin'
  const isDouyin = platformId === 'douyin'
  const platformMeta = getPlatformMeta(platformId)
  const platformIcon = platformMeta?.icon || (isDouyin ? '🎵' : '🔌')
  const platformName = platformDisplayName(platformMeta) || platformId
  const platformColor = platformMeta?.color || (isDouyin ? '#fe2c55' : '#6366f1')
  const [edit, setEdit] = useState(false)
  const [del, setDel] = useState(false)
  const [busy, setBusy] = useState(false)
  const [enabledBusy, setEnabledBusy] = useState(false)
  const [defaultBusy, setDefaultBusy] = useState(false)
  const [fpBusy, setFpBusy] = useState(false)
  const [fpEdit, setFpEdit] = useState(false)
  const [imBusy, setImBusy] = useState(false)
  const [imMsg, setImMsg] = useState('')
  const [pcBusy, setPcBusy] = useState(false)
  const [clearBusy, setClearBusy] = useState(false)
  const [proxyCheckBusy, setProxyCheckBusy] = useState(false)
  const [proxyCheckResult, setProxyCheckResult] = useState<any>(null)
  const [moreOpen, setMoreOpen] = useState(false)
  const [qrOpen, setQrOpen] = useState(false)
  const [profileBusy, setProfileBusy] = useState(false)
  const [avatarFailed, setAvatarFailed] = useState(false)

  const refreshProfile = async () => {
    setProfileBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ ok?: boolean; error?: string; profile?: AccountRow['profile'] }>(
        `/api/accounts/${encodeURIComponent(a.account_id)}/refresh_profile`,
      )
      if (r.ok) {
        setAvatarFailed(false)
        toast.success(t('acctOps.acard.profileSynced', { nick: r.profile?.nickname ? `: ${r.profile.nickname}` : '' }), {
          title: t('acctOps.acard.profileUpdatedTitle'),
        })
        props.onChanged()
      } else {
        toast.warn(r.error || t('acctOps.acard.profileSyncWarn'))
      }
    } catch (e) {
      fail(e)
    } finally {
      setProfileBusy(false)
    }
  }

  const handleCheckProxy = async () => {
    setProxyCheckBusy(true)
    setProxyCheckResult(null)
    try {
      const res = await api.post<any>(`/api/accounts/${encodeURIComponent(a.account_id)}/proxy_check`)
      setProxyCheckResult(res)
    } catch (e: any) {
      setProxyCheckResult({
        ok: false,
        verdict: 'PROXY_FAILED',
        description: e.message || String(e),
      })
    } finally {
      setProxyCheckBusy(false)
    }
  }
  const [err, setErr] = useState<ApiError | null>(null)
  const [sliderOpen, setSliderOpen] = useState(false)

  const usable = usableOf(a.material)
  const missing = missingOf(a.material)
  const cookies = typeof a.cookie_count === 'number' ? a.cookie_count : null
  const isDefault = a.is_default === true || props.isDefault === true
  const enabled = a.enabled !== false
  // 本账号自身的 sig.msToken / webid (存在性+长度, 无明文)。
  const msOwn = asItem(a.material ? a.material['sig.msToken'] : null)
  const webidOwn = asItem(
    a.material ? (a.material['webid'] ?? a.material['cookie.ttwid'] ?? a.material['sig.webid']) : null,
  )

  const toLocalErr = (e: unknown): ApiError =>
    e instanceof ApiError
      ? e
      : new ApiError(0, e instanceof Error ? e.message : String(e), undefined, 'validation')

  const fail = (e: unknown) => setErr(toLocalErr(e))

  const toggleEnabled = (v: boolean) => {
    setEnabledBusy(true)
    setErr(null)
    api
      .patch<AccountResp>(`/api/accounts/${encodeURIComponent(a.account_id)}`, { enabled: v })
      .then(() => {
        toast.success(v ? t('acctOps.acard.enabledToast') : t('acctOps.acard.disabledToast'))
        props.onChanged()
      })
      .catch(fail)
      .finally(() => setEnabledBusy(false))
  }

  const makeDefault = () => {
    setDefaultBusy(true)
    setErr(null)
    api
      .post<AccountResp>(`/api/accounts/${encodeURIComponent(a.account_id)}/default`)
      .then(() => {
        toast.success(t('acctOps.acard.setDefaultToast', { name: a.label || a.account_id }))
        props.onChanged()
      })
      .catch(fail)
      .finally(() => setDefaultBusy(false))
  }

  // F1: 随机重设设备指纹 (后端按观测格式生成并立即绑定该账号)。
  const randomizeFingerprint = () => {
    setFpBusy(true)
    setErr(null)
    api
      .post<{ ok?: boolean }>(`/api/accounts/${encodeURIComponent(a.account_id)}/fingerprint`, {
        mode: 'random',
      })
      .then(() => {
        toast.success(t('acctOps.acard.fpReboundToast'))
        props.onChanged()
      })
      .catch(fail)
      .finally(() => setFpBusy(false))
  }

  const [loginBusy, setLoginBusy] = useState(false)
  const [loginMsg, setLoginMsg] = useState('')
  const [lastCheckTs, setLastCheckTs] = useState<number | null>(null)

  // 网页登录态 ≠ 本地物料齐全：cookie 都在也可能被上游判成"用户未登录"。
  // 抖音走只读 /api/accounts/{id}/login_check；非抖音平台统一走 /api/platforms/{platform}/check_account。
  const checkLogin = () => {
    setLoginBusy(true)
    setLoginMsg('')
    if (!isDouyin) {
      api
        .post<{
          ok?: boolean
          logged_in?: boolean
          uid?: string | number
          mid?: string | number
          user_id?: string | number
          nickname?: string
          uname?: string
          username?: string
          vip_label?: string
          message?: string
          hint?: string
          error?: string
        }>(`/api/platforms/${encodeURIComponent(platformId)}/check_account`, {
          account_id: a.account_id,
        })
        .then((r) => {
          setLastCheckTs(Date.now())
          const loggedIn = typeof r.logged_in === 'boolean' ? r.logged_in : Boolean(r.ok)
          const nick = r.nickname || r.uname || r.username || ''
          const uidVal = r.uid ?? r.mid ?? r.user_id
          const uidStr =
            uidVal !== undefined && uidVal !== null && String(uidVal) !== '' ? String(uidVal) : ''
          const msg = loggedIn
            ? t('acctOps.acard.platLoginOk', { platform: platformName, nick: nick ? ` · ${nick}` : '', uid: uidStr ? ` · uid=${uidStr}` : '', vip: r.vip_label ? ` · ${r.vip_label}` : '' })
            : localizeApiError(r.message || r.hint || r.error || t('acctOps.acard.platLoginBad', { platform: platformName }))
          setLoginMsg(msg)
          if (loggedIn) {
            toast.success(msg, { title: t('acctOps.acard.platLoginOkTitle', { platform: platformName }) })
            props.onChanged()
          } else {
            toast.warn(msg, { title: t('acctOps.acard.platLoginWarnTitle', { platform: platformName }) })
          }
        })
        .catch(fail)
        .finally(() => setLoginBusy(false))
      return
    }
    api
      .get<{ ok?: boolean; status_code?: number | null; uid?: string; nickname?: string; hint?: string; error?: string }>(
        `/api/accounts/${encodeURIComponent(a.account_id)}/login_check`,
      )
      .then((r) => {
        setLastCheckTs(Date.now())
        const msg = r.ok
          ? t('acctOps.acard.webLoginOk', { uid: r.uid ? ` · uid=${r.uid}` : '', nick: r.nickname ? ` · ${r.nickname}` : '' })
          : localizeApiError(r.hint || r.error || t('acctOps.acard.webLoginBad', { code: String(r.status_code ?? '') }))
        setLoginMsg(msg)
        if (r.ok) {
          toast.success(msg, { title: t('acctOps.acard.loginOkTitle') })
          props.onChanged()
        } else {
          toast.warn(msg, { title: t('acctOps.acard.loginWarnTitle') })
        }
      })
      .catch(fail)
      .finally(() => setLoginBusy(false))
  }

  const checkIm = () => {
    setImBusy(true)
    setImMsg('')
    api
      .post<{ ok?: boolean; count?: number; hint?: string; error?: string }>(
        `/api/accounts/${encodeURIComponent(a.account_id)}/im_check`,
      )
      .then((r) => {
        setImMsg(r.ok
          ? ((r.hint ? localizeApiError(r.hint) : t('acctOps.acard.imHttpOk'))) + ` (${r.count ?? 0})`
          : localizeApiError(r.hint || r.error || t('acctOps.acard.imHttpBad')))
      })
      .catch(fail)
      .finally(() => setImBusy(false))
  }

  const importPc = () => {
    setPcBusy(true)
    setImMsg('')
    api
      .post<{
        ok?: boolean; account_id?: string; updated?: boolean
        cookie_count?: number; hint?: string; error?: string
        detail?: string; code?: string
      }>('/api/auth/pc/import', { account_id: a.account_id, dry_run: false })
      .then((r) => {
        if (r.ok) {
          setImMsg(r.updated
            ? t('acctOps.acard.pcImSaved')
            : t('acctOps.acard.pcImImported', { n: r.cookie_count ?? 0 }))
          props.onChanged()
        } else {
          setImMsg(localizeApiError(r.hint || r.detail || r.error || t('acctOps.acard.pcImFail')))
        }
      })
      .catch(fail)
      .finally(() => setPcBusy(false))
  }

  // W4: 手动粘贴导入 IM 会话（PC 客户端不可用/会话已失效时的兜底入口）。
  const [pasteOpen, setPasteOpen] = useState(false)
  const [pasteText, setPasteText] = useState('')
  const [pasteBusy, setPasteBusy] = useState(false)

  const importPaste = () => {
    setPasteBusy(true)
    setImMsg('')
    api
      .post<{
        ok?: boolean; account_id?: string; cookie_count?: number
        sid_len?: number; hint?: string; error?: string
        detail?: string; code?: string
      }>(`/api/accounts/${encodeURIComponent(a.account_id)}/im_session_import`, {
        content: pasteText,
        dry_run: false,
      })
      .then((r) => {
        if (r.ok) {
          setPasteOpen(false)
          setPasteText('')
          setImMsg(t('acctOps.acard.imSessionSaved'))
          props.onChanged()
        } else {
          setImMsg(localizeApiError(r.hint || r.detail || r.error || t('acctOps.acard.imSessionFail')))
        }
      })
      .catch(fail)
      .finally(() => setPasteBusy(false))
  }

  // W4-2: 会话诊断
  const diagIm = () => {
    setImBusy(true)
    setImMsg('')
    api
      .post<{
        ok?: boolean; verdict?: string; hint?: string; source?: string
        error?: string; last_sync?: { ts?: number; messages?: number | null }
      }>(`/api/accounts/${encodeURIComponent(a.account_id)}/im_session_diag`, {})
      .then((r) => {
        const sync = r.last_sync && r.last_sync.ts
          ? ` · ${t('acct.imDiagLastSync', {
              time: fmtTime(r.last_sync.ts),
              n: r.last_sync.messages ?? 0,
            })}`
          : ''
        setImMsg(
          localizeApiError(r.verdict || r.error || 'unknown') + ' · ' + (r.hint ? localizeApiError(r.hint) : '') + sync,
        )
      })
      .catch(fail)
      .finally(() => setImBusy(false))
  }

  // W4-2: 清除 IM 专用 sessionid (网页 Cookie 不动), 后端只清 sign_material。
  const clearIm = () => {
    setClearBusy(true)
    setImMsg('')
    api
      .post<{ ok?: boolean; cleared?: boolean; hint?: string; error?: string }>(
        `/api/accounts/${encodeURIComponent(a.account_id)}/im_session_clear`,
        {},
      )
      .then((r) => {
        setImMsg(r.cleared ? t('acct.imClearMsg') : t('acct.imClearNone'))
        props.onChanged()
      })
      .catch(fail)
      .finally(() => setClearBusy(false))
  }

  const fpg = a.fingerprint
  const fpBound = !!fpg?.fp
  const shortUid =
    a.account_id.length > 16
      ? `${a.account_id.slice(0, 8)}…${a.account_id.slice(-4)}`
      : a.account_id

  const primaryRole = a.role_tags?.[0]
  const roleLabel =
    primaryRole === 'master'
      ? t('acctOps.acard.roleMaster')
      : primaryRole === 'monitor'
        ? t('acctOps.acard.roleMonitor')
        : primaryRole === 'commenter'
          ? t('acctOps.acard.roleCommenter')
          : primaryRole === 'service'
            ? t('acctOps.acard.roleService')
            : primaryRole || ''

  // 签名材料简明状态 (webid / fp / msToken)
  const msReady = msOwn?.present === true || props.mstoken?.cached === true
  const sigToneClass =
    missing.length > 0
      ? 'is-bad'
      : usable === true
        ? 'is-ok'
        : usable === false
          ? 'is-warn'
          : ''
  const sigSummary =
    missing.length > 0
      ? t('acctOps.acard.missingN', { n: missing.length })
      : usable === true
        ? `${fpBound ? t('acctOps.acard.fpOk') : t('acctOps.acard.fpUnbound')} · ${msReady ? t('acctOps.acard.msOk') : t('acctOps.acard.msPending')}`
        : usable === false
          ? t('acctOps.acard.needRenew')
          : t('acctOps.acard.pendingCheck')
  const sigTooltip = [
    t('acctOps.acard.tipWebid', { val: webidOwn?.present ? t('acctOps.acard.valReady') : usable ? t('acctOps.acard.valAutoFill') : t('acctOps.acard.valUnknown') }),
    t('acctOps.acard.tipFp', { val: fpBound ? maskFp(fpg?.fp) : t('acctOps.acard.valUnbound') }),
    t('acctOps.acard.tipRisk', { val: msOwn?.present ? t('acctOps.acard.valOwnBytes', { n: msOwn.len ?? 0 }) : props.mstoken?.cached ? t('acctOps.acard.valGlobalCache') : t('acctOps.acard.valMissing') }),
  ].join(' | ')

  // 非抖音平台 Cookie 关键凭据存在性摘要（不展示抖音专属 UIFID/webid/msToken/IM 诊断）
  const platCookieEntries = !isDouyin
    ? extractPlatformCookieEntries(
        a.material,
        platformMeta?.required_cookies ?? [],
        platformMeta?.optional_cookies ?? [],
      )
    : []
  const platPresentCount = platCookieEntries.filter((x) => x.present).length
  const platTotalCount = platCookieEntries.length
  const platNote = typeof a.material?.note === 'string' ? a.material.note : ''
  const isPlannedReady =
    !isDouyin &&
    (platformMeta?.status === 'planned' || a.material?.platform_status === 'planned') &&
    missing.length === 0 &&
    (cookies ?? 0) > 0

  const platToneClass =
    missing.length > 0
      ? 'is-bad'
      : usable === true || (missing.length === 0 && platPresentCount > 0)
        ? 'is-ok'
        : usable === false && !isPlannedReady
          ? 'is-warn'
          : ''
  const platSummary =
    missing.length > 0
      ? t('acctOps.acard.missingReqN', { n: missing.length })
      : platTotalCount > 0
        ? t('acctOps.acard.platItemsReady', { a: platPresentCount, b: platTotalCount })
        : usable === true
          ? t('acctOps.acard.credReady')
          : (cookies ?? 0) > 0
            ? t('acctOps.acard.cookieManaged')
            : t('acctOps.acard.pendingImport')
  const platTooltip =
    platCookieEntries.length > 0
      ? platCookieEntries
          .map(
            (x) =>
              `${x.key}${x.required ? '*' : ''}: ${x.present ? (x.len !== null ? `✓(${x.len}B)` : '✓') : '✗'}`,
          )
          .join(' | ')
      : t('acctOps.acard.platCookieCount', { platform: platformName, n: cookies ?? 0 })

  const statusTone = !enabled
    ? 'bad'
    : usable === true
      ? 'ok'
      : isPlannedReady
        ? 'info'
        : usable === false
          ? 'warn'
          : 'neutral'
  const statusLabel = !enabled
    ? t('acct.disabled')
    : usable === true
      ? t('acctOps.acard.statusValid')
      : isPlannedReady
        ? t('acctOps.acard.statusManaged')
        : usable === false
          ? t('acctOps.acard.statusRenew')
          : t('acctOps.acard.pendingCheck')

  const recentTs = lastCheckTs ?? a.last_used ?? null
  const prof = a.profile as (typeof a.profile & { desc?: string }) | undefined
  const profileBio = String(prof?.signature || prof?.desc || '').trim()
  const displayNickname = (prof?.nickname || a.label || a.account_id).trim()
  const showAvatarImg = Boolean(prof?.avatar_url && !avatarFailed)
  const avatarInitial = (displayNickname || '?').slice(0, 1).toUpperCase()
  const handleLabel = isDouyin
    ? (prof?.handle ? t('acctOps.acard.dyHandle', { val: prof.handle }) : prof?.uid ? `UID ${prof.uid}` : `ID ${shortUid}`)
    : platformId === 'xiaohongshu'
      ? (prof?.handle ? t('acctOps.acard.xhsHandle', { val: prof.handle }) : prof?.uid ? `UID ${prof.uid}` : `ID ${shortUid}`)
      : (prof?.handle ? t('acctOps.acard.platHandle', { val: prof.handle }) : prof?.uid ? `UID ${prof.uid}` : `ID ${shortUid}`)
  const fmtStat = (v?: number) => {
    if (typeof v !== 'number') return '—'
    if (v >= 10000) return `${(v / 10000).toFixed(1)}w`
    return String(v)
  }

  return (
    <section
      className={'card acct-card-clean' + (!enabled ? ' is-disabled' : '')}
      style={{ height: '100%', display: 'flex', flexDirection: 'column' }}
    >
      {/* 顶行：真实头像 + 昵称 + 平台徽标 + 角色 + 平台号/简介 + 状态徽标 */}
      <div className="acct-card-top" style={{ minHeight: 74 }}>
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 11, minWidth: 0, flex: 1 }}>
          {showAvatarImg ? (
            <img
              src={prof!.avatar_url}
              alt={displayNickname}
              referrerPolicy="no-referrer"
              onError={() => setAvatarFailed(true)}
              style={{
                width: 42,
                height: 42,
                borderRadius: '50%',
                objectFit: 'cover',
                flexShrink: 0,
                border: '1.5px solid var(--line)',
                background: 'var(--bg3)',
              }}
            />
          ) : (
            <div
              aria-hidden
              style={{
                width: 42,
                height: 42,
                borderRadius: '50%',
                flexShrink: 0,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontWeight: 700,
                fontSize: 16,
                color: platformColor,
                background: `color-mix(in srgb, ${platformColor} 14%, var(--bg3))`,
                border: `1px solid color-mix(in srgb, ${platformColor} 30%, var(--line))`,
              }}
            >
              {avatarInitial}
            </div>
          )}

          <div className="acct-card-identity">
            <div className="acct-card-title-row">
              <h3 className="acct-card-name" title={displayNickname}>
                {displayNickname}
              </h3>
              <span
                className="acct-platform-chip"
                title={t('acctOps.acard.platTitle', { name: platformName, id: platformId })}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 4,
                  padding: '1px 8px',
                  borderRadius: 999,
                  fontSize: 11,
                  fontWeight: 600,
                  whiteSpace: 'nowrap',
                  color: platformColor,
                  background: `color-mix(in srgb, ${platformColor} 12%, transparent)`,
                  border: `1px solid color-mix(in srgb, ${platformColor} 32%, var(--line))`,
                }}
              >
                <span aria-hidden>{platformIcon}</span>
                <span>{platformName}</span>
              </span>
              {prof?.vip_label && <Badge tone="info">{prof.vip_label}</Badge>}
              {prof?.ip_location && <Badge tone="neutral">📍 {prof.ip_location}</Badge>}
              {roleLabel && <span className="acct-role-chip">{roleLabel}</span>}
            </div>
            <div className="acct-card-sub">
              <span className="acct-uid" title={prof?.uid || a.account_id}>{handleLabel}</span>
              {prof?.nickname && a.label && a.label !== prof.nickname ? (
                <span className="acct-sub-sep">{t('acctOps.acard.labelPrefix', { label: a.label })}</span>
              ) : null}
              {a.note ? <span className="acct-sub-sep">· {a.note}</span> : null}
              {isAdmin && a.owner_id ? (
                <span className="acct-sub-owner" title={t('acctOps.acard.ownerTitle', { owner: a.owner_id })}>
                  {t('acctOps.acard.ownerPrefix', { owner: a.owner_id })}
                </span>
              ) : null}
            </div>
            <div
              style={{
                marginTop: 4,
                minHeight: 33,
                fontSize: 11.5,
                lineHeight: 1.45,
                color: profileBio ? 'var(--fg3)' : 'var(--fg3)',
                opacity: profileBio ? 1 : 0.65,
                display: '-webkit-box',
                WebkitLineClamp: 2,
                WebkitBoxOrient: 'vertical',
                overflow: 'hidden',
                wordBreak: 'break-word',
                maxWidth: 460,
              }}
              title={profileBio || t('acctOps.acard.noBio')}
            >
              {profileBio || t('acctOps.acard.noBio')}
            </div>
          </div>
        </div>

        <div className="acct-card-badges">
          {isDefault && <Badge tone="info">{t('acctOps.acard.defaultBadge')}</Badge>}
          <Badge tone={statusTone}>{statusLabel}</Badge>
        </div>
      </div>

      {/* 平台个人资料统计带（粉丝 / 关注 / 作品 / 获赞）— 统一占位确保并排卡片水平对齐 */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(4, minmax(0, 1fr))',
          gap: 8,
          padding: '7px 10px',
          borderRadius: 10,
          background: 'var(--bg2)',
          border: '1px solid var(--line)',
          fontSize: 12,
        }}
      >
        <div>
          <span className="muted" style={{ fontSize: 11 }}>{t('acctOps.acard.statFollowers')}</span>
          <div style={{ fontWeight: 700, color: 'var(--fg)' }}>{fmtStat(prof?.follower_count)}</div>
        </div>
        <div>
          <span className="muted" style={{ fontSize: 11 }}>{t('acctOps.acard.statFollowing')}</span>
          <div style={{ fontWeight: 700, color: 'var(--fg)' }}>{fmtStat(prof?.following_count)}</div>
        </div>
        <div>
          <span className="muted" style={{ fontSize: 11 }}>{t('acctOps.acard.statWorks')}</span>
          <div style={{ fontWeight: 700, color: 'var(--fg)' }}>{fmtStat(prof?.aweme_count)}</div>
        </div>
        <div>
          <span className="muted" style={{ fontSize: 11 }}>{t('acctOps.acard.statLikes')}</span>
          <div style={{ fontWeight: 700, color: 'var(--fg)' }}>{fmtStat(prof?.favorited_count)}</div>
        </div>
      </div>

      {/* 紧凑 4 列核心指标带 */}
      <div className="acct-card-metrics">
        <div className="acct-metric-cell">
          <span className="acct-metric-lb">{t('acctOps.acard.metricCookies')}</span>
          <span className="acct-metric-val">{t('acctOps.acard.metricCookieVal', { n: cookies ?? 0 })}</span>
        </div>
        {isDouyin ? (
          <div className="acct-metric-cell" title={sigTooltip}>
            <span className="acct-metric-lb">{t('acctOps.acard.metricSignMat')}</span>
            <span className={`acct-metric-val ${sigToneClass}`}>{sigSummary}</span>
          </div>
        ) : (
          <div className="acct-metric-cell" title={platTooltip}>
            <span className="acct-metric-lb">{t('acctOps.acard.metricKeyCred')}</span>
            <span className={`acct-metric-val ${platToneClass}`}>{platSummary}</span>
          </div>
        )}
        <div className="acct-metric-cell" title={a.proxy_url || t('acctOps.acard.directLocalHint')}>
          <span className="acct-metric-lb">{t('acctOps.acard.metricProxy')}</span>
          <span className="acct-metric-val">{a.proxy_url ? t('acctOps.acard.proxyDedicated') : t('acctOps.acard.proxyDirect')}</span>
        </div>
        <div className="acct-metric-cell" title={recentTs ? fmtTime(recentTs) : undefined}>
          <span className="acct-metric-lb">{t('acctOps.acard.metricLastSync')}</span>
          <span className="acct-metric-val">{recentTs ? ago(recentTs) : t('acct.neverUsed')}</span>
        </div>
      </div>

      {missing.length > 0 && (
        <div className="acct-missing-bar" role="alert">
          <strong>{t('acct.matIncomplete')}：</strong>
          <span>{missing.join(', ')}</span>
        </div>
      )}

      {/* 可折叠技术详情：抖音展示签名与指纹；非抖音展示平台 Cookie 凭据摘要 */}
      <details className="acct-tech-details">
        <summary className="acct-tech-summary">
          {isDouyin ? t('acctOps.acard.viewDouyinDetail') : t('acctOps.acard.viewPlatDetail', { platform: platformName })}
        </summary>
        <div className="kvlist acct-tech-kv">
          <div className="kvitem">
            <span className="muted">{t('acctOps.acard.fieldPlatform')}</span>
            <span>{platformIcon} {platformName} (<Mono>{platformId}</Mono>)</span>
          </div>
          <div className="kvitem">
            <span className="muted">{t('acctOps.acard.fieldAcctId')}</span>
            <span><Mono>{a.account_id}</Mono></span>
          </div>
          <div className="kvitem">
            <span className="muted">{t('acct.created')}</span>
            <span>{fmtTime(a.created_at)}</span>
          </div>
          <div className="kvitem">
            <span className="muted">{t('acctOps.acard.fieldGroupRole')}</span>
            <span>
              {a.group_name || t('acctOps.acard.defaultGroup')}
              {a.role_tags && a.role_tags.length > 0 ? ` · ${a.role_tags.join(', ')}` : ''}
            </span>
          </div>
          {isDouyin ? (
            <>
              <div className="kvitem">
                <span className="muted">{t('acct.matUsable')}</span>
                <span>{usable === true ? t('common.yes') : usable === false ? t('common.no') : t('common.unknown')}</span>
              </div>
              <div className="kvitem">
                <span className="muted">{t('acct.msToken')}</span>
                <span>
                  {msOwn?.present === true
                    ? t('acct.msTokenOwnOk', { n: msOwn.len ?? 0 })
                    : msOwn?.present === false
                      ? t('acct.msTokenOwnAbsent')
                      : t('common.unknown')}
                </span>
              </div>
              <MstokenCacheRow mstoken={props.mstoken} />
              <div className="kvitem">
                <span className="muted">{t('acct.fp.title')}</span>
                <span>
                  {fpBound ? (
                    <Mono title={t('acct.fp.maskedHint')}>{maskFp(fpg?.fp)}</Mono>
                  ) : (
                    <span className="muted">{t('acct.fp.unbound')}</span>
                  )}
                </span>
              </div>
              <div className="kvitem">
                <span className="muted">{t('acctOps.acard.fieldVerifyToken')}</span>
                <span>
                  {fpBound ? (
                    <Mono title={t('acct.fp.maskedHint')}>{maskFp(fpg?.verify_fp)}</Mono>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </span>
              </div>
              <div className="kvitem">
                <span className="muted">{t('acct.fp.kind')} / {t('acct.fp.updated')}</span>
                <span>
                  {fpBound
                    ? `${fpg?.kind === 'custom' ? t('acct.fp.kind.custom') : t('acct.fp.kind.random')} · ${fpg?.updated_at ? fmtTime(fpg.updated_at) : '—'}`
                    : '—'}
                </span>
              </div>
            </>
          ) : (
            <>
              <div className="kvitem">
                <span className="muted">{t('acctOps.acard.fieldCredHealth')}</span>
                <span>
                  {usable === true
                    ? t('acctOps.acard.credAllPresent')
                    : isPlannedReady
                      ? t('acctOps.acard.credSlotReady')
                      : missing.length > 0
                        ? t('acctOps.acard.credMissingList', { list: missing.join(', ') })
                        : t('acctOps.acard.credWaitMore')}
                </span>
              </div>
              {platCookieEntries.length > 0 && (
                <div className="kvitem">
                  <span className="muted">{t('acctOps.acard.fieldCookieKeys')}</span>
                  <span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                    {platCookieEntries.map((item) => (
                      <Badge key={item.key} tone={item.present ? 'ok' : item.required ? 'bad' : 'neutral'}>
                        {item.key} {item.present ? (item.len !== null ? `✓(${item.len}B)` : '✓') : '✗'}
                      </Badge>
                    ))}
                  </span>
                </div>
              )}
              {platNote && (
                <div className="kvitem">
                  <span className="muted">{t('acctOps.acard.fieldPlatNote')}</span>
                  <span className="muted">{platNote}</span>
                </div>
              )}
            </>
          )}
          <div className="kvitem">
            <span className="muted">{t('acctOps.acard.fieldProxyUrl')}</span>
            <span>
              {a.proxy_url ? (
                <Mono title={a.proxy_url}>
                  {a.proxy_url.length > 28 ? a.proxy_url.slice(0, 25) + '…' : a.proxy_url}
                </Mono>
              ) : (
                <span className="muted">{t('acctOps.acard.proxyDirect')}</span>
              )}
            </span>
          </div>
        </div>
      </details>

      {/* 结构化操作底栏：单行主操作 + 折叠「更多 ▾」（含编辑/诊断/删除），吸底确保并排卡片等高对齐 */}
      <div className="acct-card-actions" style={{ marginTop: 'auto', gap: 6 }}>
        <div className="acct-card-actions-main" style={{ gap: 6 }}>
          <Button
            size="sm"
            kind={isDefault ? 'ghost' : 'default'}
            busy={defaultBusy}
            disabled={isDefault}
            onClick={makeDefault}
          >
            {isDefault ? t('acctOps.acard.isDefaultBtn') : t('acct.setDefault')}
          </Button>
          <Button size="sm" kind="default" busy={loginBusy} onClick={checkLogin} title={t('acctOps.acard.checkLoginTitle')}>
            {t('acctOps.acard.checkBtn')}
          </Button>
          <Button size="sm" kind="ghost" busy={profileBusy} onClick={() => void refreshProfile()} title={t('acctOps.acard.refreshProfileTitle')}>
            {t('acctOps.acard.refreshProfileBtn')}
          </Button>
          {isDouyin ? (
            <Button size="sm" kind="primary" onClick={() => setQrOpen(true)}>
              {t('acctOps.acard.qrRenewBtn')}
            </Button>
          ) : (
            <Button size="sm" kind="ghost" onClick={() => setEdit(true)}>
              {t('common.edit')}
            </Button>
          )}
        </div>

        <Button
          size="sm"
          kind="ghost"
          onClick={() => setMoreOpen((v) => !v)}
        >
          {moreOpen ? t('acctOps.acard.collapseMore') : t('acctOps.acard.expandMore')}
        </Button>
      </div>

      {/* 高级工具折叠区（非抖音账号隐藏抖音专属 IM / PC 客户端 / 设备指纹 / 滑块工具） */}
      {moreOpen && (
        <div className="acct-more-menu">
          <div className="acct-more-btns">
            {isDouyin && (
              <Button size="sm" kind="ghost" onClick={() => setEdit(true)}>
                ✏️ {t('common.edit')}
              </Button>
            )}
            <MaterialButton accountId={a.account_id} />
            {isDouyin && isAdmin && (
              <Button size="sm" kind="primary" busy={pcBusy} onClick={importPc}>
                {t('acct.pcImportBtn')}
              </Button>
            )}
            {isDouyin && (
              <>
                <Button size="sm" kind="ghost" onClick={() => setPasteOpen(true)}>
                  {t('acct.imPasteBtn')}
                </Button>
                <Button size="sm" kind="ghost" busy={imBusy} onClick={checkIm}>
                  {t('acct.checkImBtn')}
                </Button>
                <Button size="sm" kind="ghost" busy={imBusy} onClick={diagIm}>
                  {t('acct.imDiagBtn')}
                </Button>
                <Button size="sm" kind="ghost" busy={clearBusy} onClick={clearIm}>
                  {t('acct.imClearBtn')}
                </Button>
              </>
            )}
            <Button
              size="sm"
              kind="ghost"
              busy={proxyCheckBusy}
              onClick={handleCheckProxy}
              title={t('acctOps.acard.probeEgressTitle')}
            >
              {t('acctOps.acard.probeEgressBtn')}
            </Button>
            {isDouyin && (
              <>
                <Button size="sm" kind="ghost" busy={fpBusy} onClick={randomizeFingerprint}>
                  {t('acct.fp.randomBtn')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => setFpEdit(true)}>
                  {t('acct.fp.customBtn')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => setSliderOpen(true)}>
                  {t('acctOps.acard.sliderBtn')}
                </Button>
              </>
            )}
          </div>
          <div
            className="acct-more-toggle"
            style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}
          >
            <Toggle
              checked={enabled}
              disabled={enabledBusy}
              onChange={toggleEnabled}
              label={enabled ? t('acct.enabled') : t('acct.disabled')}
              hint={t('acct.enabledHint')}
            />
            <Button size="sm" kind="danger" onClick={() => setDel(true)}>
              🗑 {t('common.delete')}
            </Button>
          </div>
        </div>
      )}

      {err && <ErrorBox error={err} onRetry={() => setErr(null)} />}
      {loginMsg && <div className="muted hint acct-inline-msg">{loginMsg}</div>}
      {imMsg && <div className="muted hint acct-inline-msg">{imMsg}</div>}
      {proxyCheckResult && (
        <div
          style={{
            padding: '8px 10px',
            borderRadius: 'var(--radius)',
            fontSize: 12,
            background: proxyCheckResult.verdict === 'ISOLATED_OK' ? 'rgba(16, 185, 129, 0.1)' : proxyCheckResult.verdict === 'DIRECT_LOCAL' ? 'rgba(59, 130, 246, 0.1)' : 'rgba(239, 68, 68, 0.1)',
            border: `1px solid ${proxyCheckResult.verdict === 'ISOLATED_OK' ? 'var(--ok)' : proxyCheckResult.verdict === 'DIRECT_LOCAL' ? 'var(--info)' : 'var(--bad)'}`,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <strong>
              {proxyCheckResult.verdict === 'ISOLATED_OK' && t('acctOps.acard.verdictIsolated')}
              {proxyCheckResult.verdict === 'DIRECT_LOCAL' && t('acctOps.acard.verdictDirect')}
              {proxyCheckResult.verdict === 'LEAK_DETECTED' && t('acctOps.acard.verdictLeak')}
              {proxyCheckResult.verdict === 'PROXY_FAILED' && t('acctOps.acard.verdictFail')}
            </strong>
            <button
              onClick={() => setProxyCheckResult(null)}
              style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--muted)', fontSize: 13 }}
            >
              ✕
            </button>
          </div>
          <div style={{ marginTop: 4, color: 'var(--fg)' }}>
            {t('acctOps.acard.egressIpLabel')} <strong>{proxyCheckResult.egress_ip || t('acctOps.acard.valUnknown')}</strong>
            {proxyCheckResult.latency_ms && t('acctOps.acard.latencyVal', { ms: proxyCheckResult.latency_ms })}
          </div>
          <div className="muted hint" style={{ marginTop: 2 }}>
            {proxyCheckResult.description}
          </div>
        </div>
      )}

      {isDouyin && (
        <Modal
          open={qrOpen}
          title={t('acctOps.acard.qrRenewModalTitle', { name: a.label || a.account_id })}
          onClose={() => setQrOpen(false)}
          width={640}
        >
          <QrLogin
            onImported={() => {
              setQrOpen(false)
              toast.success(t('acctOps.acard.qrRenewOkToast', { name: a.label || a.account_id }), { title: t('acctOps.acard.qrRenewOkTitle') })
              props.onChanged()
            }}
          />
        </Modal>
      )}

      <EditModal
        open={edit}
        account={a}
        onClose={() => setEdit(false)}
        onSaved={() => {
          setEdit(false)
          props.onChanged()
        }}
      />

      {isDouyin && (
        <FingerprintModal
          open={fpEdit}
          account={a}
          onClose={() => setFpEdit(false)}
          onSaved={() => {
            setFpEdit(false)
            props.onChanged()
          }}
        />
      )}

      {isDouyin && (
        <SliderVerifyModal
          open={sliderOpen}
          onClose={() => setSliderOpen(false)}
          onSuccess={() => {
            props.onChanged()
          }}
          accountId={a.account_id}
          scene="account"
          title={t('acctOps.acard.sliderModalTitle', { name: a.label || a.account_id })}
          hint={t('acctOps.acard.sliderModalHint')}
        />
      )}

      {/* W4: 粘贴导入 IM 会话 —— 内容只在受控 state，关弹窗即清空 */}
      {isDouyin && (
        <Modal
          open={pasteOpen}
          title={t('acct.imPasteTitle')}
          onClose={() => {
            setPasteOpen(false)
            setPasteText('')
          }}
          footer={
            <>
              <Button
                kind="ghost"
                onClick={() => {
                  setPasteOpen(false)
                  setPasteText('')
                }}
              >
                {t('common.cancel')}
              </Button>
              <Button
                kind="primary"
                busy={pasteBusy}
                disabled={!pasteText.trim()}
                onClick={importPaste}
              >
                {t('acct.imPasteBtn')}
              </Button>
            </>
          }
        >
          <Stack gap={8}>
            <p className="muted hint" style={{ margin: 0 }}>
              {t('acct.imPasteHint')}
            </p>
            <Field label={t('acct.imPastePlaceholder')}>
              <Textarea
                rows={6}
                value={pasteText}
                onChange={(v: string) => setPasteText(v)}
                placeholder={t('acct.imPastePlaceholder')}
              />
            </Field>
          </Stack>
        </Modal>
      )}

      <Confirm
        open={del}
        danger
        busy={busy}
        title={t('acct.deleteTitle')}
        confirmLabel={t('acct.deleteForever')}
        onCancel={() => setDel(false)}
        onConfirm={() => {
          setBusy(true)
          setErr(null)
          api
            .del(`/api/accounts/${encodeURIComponent(a.account_id)}`)
            .then(() => {
              setDel(false)
              toast.success(t('acctOps.acard.deletedToast', { name: a.label || a.account_id }))
              props.onChanged()
            })
            .catch((e: unknown) => setErr(toLocalErr(e)))
            .finally(() => setBusy(false))
        }}
        body={
          <>
            <p>
              {t('acct.deleteBody')} <Mono>{a.account_id}</Mono>
              {a.label ? ` (${a.label})` : ''} {t('acct.deleteBodyTail')}
            </p>
            <p className="muted hint">{t('acct.deleteHint')}</p>
          </>
        }
      />
    </section>
  )
}

// ---------------------------------------------------------------- 物料

/**
 * /api/accounts/{id}/material 返回的是"存在性 + 长度"报告, 不是明文。
 * 这里仍然按敏感数据对待: 不落任何前端存储, 关闭弹窗即丢。
 */
function MaterialButton(props: { accountId: string }) {
  useLang()
  const [open, setOpen] = useState(false)
  const [state, setState] = useState<{ loading: boolean; error: ApiError | null; data: unknown }>({
    loading: false,
    error: null,
    data: null,
  })

  const load = () => {
    setOpen(true)
    setState({ loading: true, error: null, data: null })
    api
      .get<{ material?: MaterialReport }>(`/api/accounts/${encodeURIComponent(props.accountId)}/material`)
      .then((r) => setState({ loading: false, error: null, data: r.material ?? {} }))
      .catch((e: unknown) =>
        setState({
          loading: false,
          error:
            e instanceof ApiError
              ? e
              : new ApiError(0, e instanceof Error ? e.message : String(e), undefined, 'validation'),
          data: null,
        }),
      )
  }

  return (
    <>
      <Button size="sm" kind="ghost" onClick={load}>
        {t('acct.viewMaterial')}
      </Button>
      <Modal
        open={open}
        title={
          <span>
            {t('acct.materialReport')} · <Mono>{props.accountId}</Mono>
          </span>
        }
        onClose={() => {
          setOpen(false)
          setState({ loading: false, error: null, data: null })
        }}
      >
        <Stack gap={8}>
        <div
          style={{
            border: '1px solid var(--warn)',
            borderRadius: 'var(--radius)',
            padding: '8px 10px',
            fontSize: 12.5,
          }}
        >
          <strong style={{ color: 'var(--warn)' }}>{t('acct.sensitiveList')}</strong>
          <div className="muted">
            {t('acct.sensitiveListHint1')} {t('acctOps.acard.maskedSummary')}{' '}
            {t('acct.sensitiveListHint2')}
          </div>
        </div>
        {state.loading ? (
          <Loading label={t('acct.loadingReport')} />
        ) : state.error ? (
          <ErrorBox error={state.error} />
        ) : (
          <MaterialTable report={(state.data ?? {}) as MaterialReport} />
        )}
      </Stack>
      </Modal>
    </>
  )
}

function MaterialTable(props: { report: MaterialReport }) {
  const rowMap = new Map<string, { present: boolean | null; len: number | null } | null>()
  for (const [k, v] of Object.entries(props.report)) {
    if (MATERIAL_META_KEYS.has(k)) continue
    rowMap.set(k, asItem(v))
  }
  const ckMap = props.report.cookies
  if (ckMap && typeof ckMap === 'object' && !Array.isArray(ckMap)) {
    for (const [k, v] of Object.entries(ckMap as Record<string, unknown>)) {
      if (rowMap.has(k)) continue
      const item = asItem(v)
      rowMap.set(k, item ?? { present: Boolean(v), len: null })
    }
  }
  const rows = Array.from(rowMap.entries())
    .map(([key, item]) => ({ key, item }))
    .sort((x, y) => Number(y.item?.present === true) - Number(x.item?.present === true))
  const missing = missingOf(props.report)
  const usable = usableOf(props.report)
  return (
    <>
      <Row gap={8}>
        <Badge tone={usable === true ? 'ok' : usable === false ? 'bad' : 'neutral'}>
          usable = {String(usable ?? t('common.unknown'))}
        </Badge>
        {missing.length > 0 && <Badge tone="bad">{t('acct.missingRequired', { n: missing.length })}</Badge>}
      </Row>
      <div className="tablewrap scroll" style={{ maxHeight: 380 }}>
        <table className="tbl">
          <thead>
            <tr>
              <th>{t('acct.mat')}</th>
              <th className="shrink">{t('acct.present')}</th>
              <th className="shrink num">{t('acct.length')}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.key}>
                <td className="clip" title={r.key}>
                  <Mono>{r.key}</Mono>
                </td>
                <td className="shrink">
                  {r.item?.present === null ? (
                    <span className="muted">—</span>
                  ) : (
                    <Badge tone={r.item?.present ? 'ok' : 'bad'}>{String(r.item?.present)}</Badge>
                  )}
                </td>
                <td className="shrink num muted">{r.item?.len ?? '—'}</td>
              </tr>
            ))}
            {!rows.length && (
              <tr>
                <td colSpan={3} className="muted">
                  {t('acct.reportEmpty')}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {missing.length > 0 && (
        <div className="muted hint">
          {t('acct.requiredMissing', { list: missing.join(', ') })}
        </div>
      )}
    </>
  )
}

// ---------------------------------------------------------------- 编辑弹窗

function EditModal(props: {
  open: boolean
  account: AccountRow
  onClose: () => void
  onSaved: () => void
}) {
  useLang()
  const [label, setLabel] = useState(props.account.label ?? '')
  const [note, setNote] = useState(props.account.note ?? '')
  const [enabled, setEnabled] = useState(props.account.enabled !== false)
  const [proxyUrl, setProxyUrl] = useState(props.account.proxy_url ?? '')
  const [groupName, setGroupName] = useState(props.account.group_name ?? t('acctOps.acard.defaultGroup'))
  const [roleTags, setRoleTags] = useState<string[]>(props.account.role_tags ?? ['master', 'monitor'])
  const [cookie, setCookie] = useState('')
  const [reveal, setReveal] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)

  const wipe = () => {
    setCookie('')
    setReveal(false)
    setLabel(props.account.label ?? '')
    setNote(props.account.note ?? '')
    setEnabled(props.account.enabled !== false)
    setProxyUrl(props.account.proxy_url ?? '')
    setGroupName(props.account.group_name ?? t('acctOps.acard.defaultGroup'))
    setRoleTags(props.account.role_tags ?? ['master', 'monitor'])
  }
  const close = () => {
    wipe()
    props.onClose()
  }

  const parsed = (() => {
    if (!cookie.trim()) return null
    try {
      const c = parseCookieInput(cookie)
      return { ok: true as const, count: Object.keys(c).length }
    } catch (e) {
      return { ok: false as const, error: (e as Error).message }
    }
  })()

  const submit = () => {
    const body: Record<string, unknown> = {
      label,
      note,
      enabled,
      proxy_url: proxyUrl.trim() ? proxyUrl.trim() : null,
      group_name: groupName.trim() || t('acctOps.acard.defaultGroup'),
      role_tags: roleTags,
    }
    if (cookie.trim()) body.cookies = parseCookieInput(cookie)
    setBusy(true)
    setErr(null)
    api
      .patch<AccountResp>(`/api/accounts/${encodeURIComponent(props.account.account_id)}`, body)
      .then(() => {
        wipe()
        props.onSaved()
      })
      .catch((e: unknown) =>
        setErr(
          e instanceof ApiError
            ? e
            : new ApiError(0, e instanceof Error ? e.message : String(e), undefined, 'validation'),
        ),
      )
      .finally(() => setBusy(false))
  }

  return (
    <Modal
      open={props.open}
      title={
        <span>
          {t('acct.editTitle')} · <Mono>{props.account.account_id}</Mono>
        </span>
      }
      onClose={close}
      footer={
        <>
          <Button onClick={close} disabled={busy}>
            {t('common.cancel')}
          </Button>
          <Button kind="primary" busy={busy} onClick={submit}>
            {t('common.save')}
          </Button>
        </>
      }
    >
      <Field label={t('acct.labelField')}>
        <Input value={label} onChange={setLabel} placeholder={t('acct.labelPh')} disabled={busy} />
      </Field>
      <Field label={t('acct.noteField')}>
        <Input value={note} onChange={setNote} placeholder={t('common.optional')} disabled={busy} />
      </Field>
      <Field label={t('acctOps.acard.editGroupLabel')} hint={t('acctOps.acard.editGroupHint')}>
        <Input value={groupName} onChange={setGroupName} placeholder={t('acctOps.acard.defaultGroup')} disabled={busy} />
      </Field>
      <Field label={t('acctOps.acard.editRoleLabel')} hint={t('acctOps.acard.editRoleHint')}>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 4 }}>
          {[
            { tag: 'master', label: t('acctOps.acard.roleOptMaster') },
            { tag: 'monitor', label: t('acctOps.acard.roleOptMonitor') },
            { tag: 'commenter', label: t('acctOps.acard.roleOptCommenter') },
            { tag: 'service', label: t('acctOps.acard.roleOptService') },
          ].map((item) => {
            const active = roleTags.includes(item.tag)
            return (
              <Button
                key={item.tag}
                size="sm"
                kind={active ? 'primary' : 'ghost'}
                disabled={busy}
                onClick={() => {
                  if (active) {
                    setRoleTags(roleTags.filter((t) => t !== item.tag))
                  } else {
                    setRoleTags([...roleTags, item.tag])
                  }
                }}
              >
                {active ? `✓ ${item.label}` : `+ ${item.label}`}
              </Button>
            )
          })}
        </div>
      </Field>
      <Field
        label={t('acctOps.acard.editProxyLabel')}
        hint={t('acctOps.acard.editProxyHint')}
      >
        <Input
          value={proxyUrl}
          onChange={setProxyUrl}
          placeholder={t('acctOps.acard.editProxyPh')}
          disabled={busy}
        />
      </Field>
      <Toggle
        checked={enabled}
        onChange={setEnabled}
        disabled={busy}
        label={t('acct.enabled')}
        hint={t('acct.enabledHint')}
      />
      <Field
        label={t('acct.cookieField')}
        hint={t('acct.cookieFieldHint')}
      >
        {reveal ? (
          <Textarea value={cookie} onChange={setCookie} rows={4} disabled={busy} />
        ) : (
          <Input type="password" value={cookie} onChange={setCookie} disabled={busy} />
        )}
      </Field>
      <Row gap={8}>
        <Button size="sm" kind="ghost" onClick={() => setReveal((r) => !r)} disabled={busy}>
          {reveal ? t('acct.hideCookie') : t('acct.showCookie')}
        </Button>
        {cookie.trim() && (
          <span className="muted hint">
            {parsed?.ok === true
              ? t('acct.willSubmit', { n: parsed.count })
              : parsed?.ok === false
                ? t('acct.parseFailed', { err: parsed.error })
                : ''}
          </span>
        )}
      </Row>
      <div
        style={{
          border: '1px solid var(--warn)',
          borderRadius: 'var(--radius)',
          padding: '7px 9px',
          marginTop: 10,
          fontSize: 12.5,
        }}
      >
        <strong style={{ color: 'var(--warn)' }}>{t('acct.rederiveTitle')}</strong>
        <div className="muted">
          {t('acct.rederiveHint1')} <Mono>AccountStore.update()</Mono>{' '}
          {t('acct.rederiveHint2')}
        </div>
      </div>
      {err && (
        <div className="errbox" role="alert" style={{ marginTop: 8 }}>
          <div className="errbox-hd">
            <strong>{t('acct.saveFailed', { status: err.status })}</strong>
          </div>
          <ul>
            {err.errors.map((e, i) => (
              <li key={i}>{e}</li>
            ))}
          </ul>
        </div>
      )}
    </Modal>
  )
}

// ---------------------------------------------------------------- 设备指纹

/**
 * F1 自定义设备指纹弹窗: fp 与 verifyFp 双输入框。
 * 后端仅做硬性校验 (非空、无空白/换行、不含 cookie 凭据值); 校验不过
 * 返回 400 + 原因, 由 ErrorBox 直接展示。只保留输入, 成功即清空。
 */
function FingerprintModal(props: {
  open: boolean
  account: AccountRow
  onClose: () => void
  onSaved: () => void
}) {
  const [fp, setFp] = useState('')
  const [verifyFp, setVerifyFp] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)

  const close = () => {
    setFp('')
    setVerifyFp('')
    props.onClose()
  }

  const submit = () => {
    setBusy(true)
    setErr(null)
    api
      .post<{ ok?: boolean }>(
        `/api/accounts/${encodeURIComponent(props.account.account_id)}/fingerprint`,
        { mode: 'custom', fp: fp.trim(), verify_fp: verifyFp.trim() },
      )
      .then(() => {
        setFp('')
        setVerifyFp('')
        props.onSaved()
      })
      .catch((e: unknown) =>
        setErr(
          e instanceof ApiError
            ? e
            : new ApiError(0, e instanceof Error ? e.message : String(e), undefined, 'validation'),
        ),
      )
      .finally(() => setBusy(false))
  }

  return (
    <Modal
      open={props.open}
      title={
        <span>
          {t('acct.fp.modalTitle')} · <Mono>{props.account.account_id}</Mono>
        </span>
      }
      onClose={close}
      footer={
        <>
          <Button onClick={close} disabled={busy}>
            {t('common.cancel')}
          </Button>
          <Button kind="primary" busy={busy} disabled={!fp.trim() || !verifyFp.trim()} onClick={submit}>
            {t('common.save')}
          </Button>
        </>
      }
    >
      <Field label={t('acct.fp.fieldFp')} hint={t('acct.fp.formatHint')}>
        <Input value={fp} onChange={setFp} placeholder={t('acct.fp.placeholder')} disabled={busy} />
      </Field>
      <Field label={t('acct.fp.fieldVerifyFp')}>
        <Input value={verifyFp} onChange={setVerifyFp} placeholder={t('acct.fp.placeholder')} disabled={busy} />
      </Field>
      <div className="muted hint">{t('acct.fp.hardRule')}</div>
      <div
        style={{
          border: '1px solid var(--warn)',
          borderRadius: 'var(--radius)',
          padding: '7px 9px',
          marginTop: 10,
          fontSize: 12.5,
        }}
      >
        <strong style={{ color: 'var(--warn)' }}>{t('acct.fp.honestTitle')}</strong>
        <div className="muted">{t('acct.fp.honestBody')}</div>
      </div>
      {err && <ErrorBox error={err} onRetry={() => setErr(null)} />}
    </Modal>
  )
}
