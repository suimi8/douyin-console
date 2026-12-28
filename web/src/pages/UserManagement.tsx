import React, { useEffect, useState, useCallback, useMemo } from 'react'
import { createPortal } from 'react-dom'
import { api, ApiError } from '../api'
import { usePageActive } from '../app/PageActivityContext'
import type { SaaSUser } from '../types'
import { useAuth } from '../AuthContext'
import PageSettings from '../components/settings/PageSettings'
import { toast } from '../components/Toast'
import { getLocaleTag, t, useLang } from '../i18n'
import { localizeVipBadge } from '../lib/vipI18n'

export default function UserManagement() {
  useLang()
  const pageActive = usePageActive()
  const { user: currentUser } = useAuth()
  const [users, setUsers] = useState<SaaSUser[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)

  // 筛选与搜索状态
  const [filterKeyword, setFilterKeyword] = useState('')
  const [filterVipLevel, setFilterVipLevel] = useState<string>('all')
  const [filterStatus, setFilterStatus] = useState<string>('all')

  // 批量选择状态
  const [selectedUserIds, setSelectedUserIds] = useState<Set<string>>(new Set())

  // 单用户新建弹窗
  const [showCreateModal, setShowCreateModal] = useState(false)
  const [newUsername, setNewUsername] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [newRole, setNewRole] = useState<'admin' | 'user'>('user')
  const [newVipLevel, setNewVipLevel] = useState<number>(0)
  const [newVipDays, setNewVipDays] = useState<number>(30)
  const [newNote, setNewNote] = useState('')
  const [createBusy, setCreateBusy] = useState(false)

  // 单用户重置密码弹窗
  const [resetTargetUser, setResetTargetUser] = useState<SaaSUser | null>(null)
  const [resetPassword, setResetPassword] = useState('')
  const [resetBusy, setResetBusy] = useState(false)

  // 单用户 VIP 配置弹窗
  const [vipTargetUser, setVipTargetUser] = useState<SaaSUser | null>(null)
  const [vipLevel, setVipLevel] = useState<number>(0)
  const [vipDurationDays, setVipDurationDays] = useState<number>(30)
  const [customQuota, setCustomQuota] = useState<string>('')
  const [customMaxAccounts, setCustomMaxAccounts] = useState<string>('')
  const [resetTodayQuota, setResetTodayQuota] = useState<boolean>(false)
  const [vipBusy, setVipBusy] = useState(false)

  // 批量 VIP 配置弹窗
  const [showBatchVipModal, setShowBatchVipModal] = useState(false)
  const [batchVipLevel, setBatchVipLevel] = useState<number>(1)
  const [batchDurationDays, setBatchDurationDays] = useState<number>(30)
  const [batchCustomQuota, setBatchCustomQuota] = useState<string>('')
  const [batchCustomMaxAccounts, setBatchCustomMaxAccounts] = useState<string>('')
  const [batchResetTodayQuota, setBatchResetTodayQuota] = useState<boolean>(false)
  const [batchBusy, setBatchBusy] = useState(false)

  // 行内「更多」操作下拉菜单状态（Portal 定位，避免被表格 overflow 裁切）
  const [actionMenu, setActionMenu] = useState<{ user: SaaSUser; top: number; left: number; openUp: boolean } | null>(null)

  const openRowActionMenu = (u: SaaSUser, anchorEl: HTMLButtonElement) => {
    if (actionMenu?.user.id === u.id) {
      setActionMenu(null)
      return
    }
    const rect = anchorEl.getBoundingClientRect()
    const menuWidth = 148
    const menuHeight = 128
    const openUp = rect.bottom + menuHeight + 12 > window.innerHeight && rect.top > menuHeight + 12
    const left = Math.max(8, Math.min(rect.right - menuWidth, window.innerWidth - menuWidth - 8))
    const top = openUp ? rect.top - 6 : rect.bottom + 6
    setActionMenu({ user: u, top, left, openUp })
  }

  useEffect(() => {
    if (!actionMenu) return
    const close = () => setActionMenu(null)
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null
      if (target?.closest('[data-user-action-menu="true"]')) return
      setActionMenu(null)
    }
    window.addEventListener('mousedown', onPointerDown)
    window.addEventListener('resize', close)
    window.addEventListener('scroll', close, true)
    return () => {
      window.removeEventListener('mousedown', onPointerDown)
      window.removeEventListener('resize', close)
      window.removeEventListener('scroll', close, true)
    }
  }, [actionMenu])

  useEffect(() => {
    if (!pageActive) {
      setActionMenu(null)
      return
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      if (actionMenu) setActionMenu(null)
      else if (vipTargetUser && !vipBusy) setVipTargetUser(null)
      else if (resetTargetUser && !resetBusy) setResetTargetUser(null)
      else if (showCreateModal && !createBusy) setShowCreateModal(false)
      else if (showBatchVipModal && !batchBusy) setShowBatchVipModal(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [pageActive, actionMenu, vipTargetUser, vipBusy, resetTargetUser, resetBusy, showCreateModal, createBusy, showBatchVipModal, batchBusy])

  const fetchUsers = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await api.get<{ users: SaaSUser[] }>('/api/admin/users')
      if (res && Array.isArray(res.users)) {
        setUsers(res.users)
      }
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.message)
      } else {
        setError(t('acctOps.users.loadErr'))
      }
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchUsers()
  }, [fetchUsers])

  // 过滤后的用户列表
  const filteredUsers = useMemo(() => {
    return users.filter((u) => {
      // 关键词筛选
      if (filterKeyword.trim()) {
        const kw = filterKeyword.trim().toLowerCase()
        const match =
          u.username.toLowerCase().includes(kw) ||
          u.id.toLowerCase().includes(kw) ||
          (u.note && u.note.toLowerCase().includes(kw))
        if (!match) return false
      }
      // 会员等级筛选
      if (filterVipLevel !== 'all') {
        if (filterVipLevel === 'admin') {
          if (u.role !== 'admin') return false
        } else {
          const lvl = parseInt(filterVipLevel, 10)
          if (u.vip_level !== lvl || u.role === 'admin') return false
        }
      }
      // 状态筛选
      if (filterStatus !== 'all') {
        if (u.status !== filterStatus) return false
      }
      return true
    })
  }, [users, filterKeyword, filterVipLevel, filterStatus])

  // 可批量操作的用户 (排除主管理员 admin)
  const selectableUsers = useMemo(() => {
    return filteredUsers.filter((u) => u.username !== 'admin' && u.id !== 'admin')
  }, [filteredUsers])

  const isAllSelected = selectableUsers.length > 0 && selectableUsers.every((u) => selectedUserIds.has(u.id))

  const toggleSelectAll = () => {
    if (isAllSelected) {
      setSelectedUserIds(new Set())
    } else {
      setSelectedUserIds(new Set(selectableUsers.map((u) => u.id)))
    }
  }

  const toggleSelectUser = (id: string) => {
    const next = new Set(selectedUserIds)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    setSelectedUserIds(next)
  }

  // 批量配置 VIP 提交
  const handleBatchSaveVip = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!selectedUserIds.size) return
    setBatchBusy(true)
    setError(null)
    try {
      const payload: any = {
        user_ids: Array.from(selectedUserIds),
        vip_level: batchVipLevel,
        duration_days: batchDurationDays,
        reset_today_quota: batchResetTodayQuota,
      }
      if (batchCustomQuota.trim() !== '') {
        payload.custom_quota = parseInt(batchCustomQuota.trim(), 10)
      }
      if (batchCustomMaxAccounts.trim() !== '') {
        payload.custom_max_accounts = parseInt(batchCustomMaxAccounts.trim(), 10)
      }

      const res = await api.post<{ ok: boolean; success_count: number }>('/api/admin/users/batch_vip', payload)
      setShowBatchVipModal(false)
      setSelectedUserIds(new Set())
      setSuccess(t('acctOps.users.batchVipOk', { n: res.success_count || selectedUserIds.size }))
      setTimeout(() => setSuccess(null), 3500)
      fetchUsers()
    } catch (err) {
      if (err instanceof ApiError) setError(err.message)
      else setError(t('acctOps.users.batchVipFail'))
    } finally {
      setBatchBusy(false)
    }
  }

  // 批量更改状态 (启用 / 禁用)
  const handleBatchToggleStatus = async (status: 'active' | 'disabled') => {
    if (!selectedUserIds.size) return
    const count = selectedUserIds.size
    const actionLabel = status === 'active' ? t('acctOps.users.actEnable') : t('acctOps.users.actDisable')
    if (!confirm(t('acctOps.users.confirmBatchStatus', { action: actionLabel, n: count }))) return

    try {
      const res = await api.post<{ ok: boolean; success_count: number }>('/api/admin/users/batch_status', {
        user_ids: Array.from(selectedUserIds),
        status,
      })
      setSelectedUserIds(new Set())
      setSuccess(t('acctOps.users.batchStatusOk', { action: actionLabel, n: res.success_count || count }))
      setTimeout(() => setSuccess(null), 3500)
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('acctOps.users.batchStatusFail', { action: actionLabel }))
    }
  }

  // 批量重置配额
  const handleBatchResetQuota = async () => {
    if (!selectedUserIds.size) return
    const count = selectedUserIds.size
    if (!confirm(t('acctOps.users.confirmBatchQuota', { n: count }))) return

    try {
      const res = await api.post<{ ok: boolean; success_count: number }>('/api/admin/users/batch_reset_quota', {
        user_ids: Array.from(selectedUserIds),
      })
      setSuccess(t('acctOps.users.batchQuotaOk', { n: res.success_count || count }))
      setTimeout(() => setSuccess(null), 3500)
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('acctOps.users.batchQuotaFail'))
    }
  }

  // 单个用户创建
  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!newUsername.trim() || !newPassword.trim()) {
      setError(t('acctOps.users.emptyCreds'))
      return
    }
    setCreateBusy(true)
    setError(null)
    try {
      await api.post('/api/admin/users', {
        username: newUsername.trim(),
        password: newPassword.trim(),
        role: newRole,
        note: newNote.trim(),
        vip_level: newVipLevel,
        vip_days: newVipDays,
      })
      setShowCreateModal(false)
      setNewUsername('')
      setNewPassword('')
      setNewNote('')
      setNewVipLevel(0)
      setSuccess(t('acctOps.users.createOk'))
      setTimeout(() => setSuccess(null), 3000)
      fetchUsers()
    } catch (err) {
      if (err instanceof ApiError) setError(err.message)
      else setError(t('acctOps.users.createFail'))
    } finally {
      setCreateBusy(false)
    }
  }

  const handleToggleStatus = async (target: SaaSUser) => {
    const nextStatus = target.status === 'active' ? 'disabled' : 'active'
    if (target.username === 'admin' || target.id === 'admin') {
      toast.warn(t('acctOps.users.adminNoDisable'))
      return
    }
    if (!confirm(t('acctOps.users.confirmStatus', { name: target.username, status: nextStatus === 'active' ? t('acctOps.users.stActive') : t('acctOps.users.stDisabled') }))) {
      return
    }
    try {
      await api.patch(`/api/admin/users/${target.id}`, { status: nextStatus })
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('acctOps.users.statusFail'))
    }
  }

  const handleToggleRole = async (target: SaaSUser) => {
    const nextRole = target.role === 'admin' ? 'user' : 'admin'
    if (target.username === 'admin' || target.id === 'admin') {
      toast.warn(t('acctOps.users.adminNoRole'))
      return
    }
    if (!confirm(t('acctOps.users.confirmRole', { name: target.username, role: nextRole === 'admin' ? t('acctOps.auditLog.roleAdmin') : t('acctOps.users.roleNormal') }))) {
      return
    }
    try {
      await api.patch(`/api/admin/users/${target.id}`, { role: nextRole })
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('acctOps.users.roleFail'))
    }
  }

  const handleResetPassword = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!resetTargetUser || !resetPassword.trim()) return
    setResetBusy(true)
    try {
      await api.patch(`/api/admin/users/${resetTargetUser.id}`, { password: resetPassword.trim() })
      setResetTargetUser(null)
      setResetPassword('')
      setSuccess(t('acctOps.users.resetPwdOk', { name: resetTargetUser.username }))
      setTimeout(() => setSuccess(null), 3000)
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('acctOps.users.resetPwdFail'))
    } finally {
      setResetBusy(false)
    }
  }

  const openVipModal = (target: SaaSUser) => {
    if (target.username === 'admin' || target.id === 'admin') return
    setVipTargetUser(target)
    const lvl = target.vip_level ?? 0
    setVipLevel(lvl)
    setVipDurationDays(30)
    const defaultQuotaByTier: Record<number, string> = { 0: '20', 1: '200', 2: '1000', 3: '10000' }
    const defaultAccountsByTier: Record<number, string> = { 0: '1', 1: '5', 2: '20', 3: '100' }
    setCustomQuota(
      target.quota_daily_limit !== undefined && target.quota_daily_limit !== null
        ? String(target.quota_daily_limit)
        : (defaultQuotaByTier[lvl] ?? ''),
    )
    setCustomMaxAccounts(
      target.max_accounts !== undefined && target.max_accounts !== null
        ? String(target.max_accounts)
        : (defaultAccountsByTier[lvl] ?? ''),
    )
    setResetTodayQuota(false)
  }

  const handleSaveVip = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!vipTargetUser) return
    setVipBusy(true)
    try {
      const payload: any = {
        vip_level: vipLevel,
        duration_days: vipDurationDays,
        reset_today_quota: resetTodayQuota,
      }
      if (customQuota.trim() !== '') {
        payload.custom_quota = parseInt(customQuota.trim(), 10)
      }
      if (customMaxAccounts.trim() !== '') {
        payload.custom_max_accounts = parseInt(customMaxAccounts.trim(), 10)
      }

      await api.patch(`/api/admin/users/${vipTargetUser.id}/vip`, payload)
      setVipTargetUser(null)
      setSuccess(t('acctOps.users.vipUpdateOk', { name: vipTargetUser.username }))
      setTimeout(() => setSuccess(null), 3000)
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('acctOps.users.vipUpdateFail'))
    } finally {
      setVipBusy(false)
    }
  }

  const handleDeleteUser = async (target: SaaSUser) => {
    if (target.username === 'admin' || target.id === 'admin') {
      toast.warn(t('acctOps.users.adminNoDelete'))
      return
    }
    if (!confirm(t('acctOps.users.confirmDelete', { name: target.username }))) {
      return
    }
    try {
      await api.delete(`/api/admin/users/${target.id}`)
      setSuccess(t('acctOps.users.deleteOk', { name: target.username }))
      setTimeout(() => setSuccess(null), 3000)
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('acctOps.users.deleteFail'))
    }
  }

  if (currentUser?.role !== 'admin') {
    return (
      <div className="card" style={{ padding: 32, textAlign: 'center' }}>
        <h3>{t('acctOps.users.noPermTitle')}</h3>
        <p style={{ color: 'var(--text-muted)' }}>{t('acctOps.users.noPermDesc')}</p>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* Top Banner */}
      <div
        className="card"
        style={{
          padding: '18px 24px',
          display: 'flex',
          flexDirection: 'row',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 12,
        }}
      >
        <div style={{ minWidth: 0 }}>
          <h2 style={{ margin: '0 0 6px', fontSize: 20, fontWeight: 700 }}>
            {t('acctOps.users.title')}
          </h2>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted)' }}>
            {t('acctOps.users.subtitle')}
          </p>
        </div>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', flexShrink: 0 }}>
          <PageSettings
            prefixes={['guest.']}
            buttonLabel={t('acctOps.users.guestBtn')}
            buttonKind="default"
            title={t('acctOps.users.guestTitle')}
          />
          <button className="btn btn-secondary" onClick={fetchUsers} disabled={loading}>
            {loading ? t('acctOps.adminAccts.refreshing') : t('acctOps.users.refreshBtn')}
          </button>
          <button className="btn btn-primary" onClick={() => setShowCreateModal(true)}>
            {t('acctOps.users.createBtn')}
          </button>
        </div>
      </div>

      {error && (
        <div style={{ padding: '12px 16px', background: 'rgba(239, 68, 68, 0.1)', color: '#ef4444', borderRadius: 8, border: '1px solid rgba(239, 68, 68, 0.3)' }}>
          {error}
        </div>
      )}

      {success && (
        <div style={{ padding: '12px 16px', background: 'rgba(16, 185, 129, 0.1)', color: '#10b981', borderRadius: 8, border: '1px solid rgba(16, 185, 129, 0.3)' }}>
          {success}
        </div>
      )}

      {/* 筛选与检索工具栏 (并排布局) */}
      <div style={{
        padding: '12px 18px',
        display: 'flex',
        flexDirection: 'row',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexWrap: 'wrap',
        gap: 12,
        background: 'var(--bg2)',
        border: '1px solid var(--line)',
        borderRadius: 'var(--radius, 10px)',
        boxShadow: 'var(--shadow-card)',
        minHeight: 'auto'
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', flex: '1 1 500px' }}>
          {/* 搜索框 */}
          <div style={{ position: 'relative', minWidth: 200, flex: '1 1 200px' }}>
            <input
              type="text"
              className="input"
              value={filterKeyword}
              onChange={(e) => setFilterKeyword(e.target.value)}
              placeholder={t('acctOps.users.searchPh')}
              style={{ width: '100%', padding: '6px 12px', fontSize: 13 }}
            />
          </div>

          {/* 会员等级筛选 */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>{t('acctOps.users.tierLabel')}</span>
            <select
              className="input"
              value={filterVipLevel}
              onChange={(e) => setFilterVipLevel(e.target.value)}
              style={{ padding: '5px 10px', fontSize: 12, minWidth: 140 }}
            >
              <option value="all">{t('acctOps.users.allTiers')}</option>
              <option value="0">{t('acctOps.users.optVip0')}</option>
              <option value="1">{t('acctOps.users.optVip1')}</option>
              <option value="2">{t('acctOps.users.optVip2')}</option>
              <option value="3">{t('acctOps.users.optVip3')}</option>
              <option value="admin">{t('acctOps.users.optAdmin')}</option>
            </select>
          </div>

          {/* 状态筛选 */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>{t('acctOps.users.statusLabel')}</span>
            <select
              className="input"
              value={filterStatus}
              onChange={(e) => setFilterStatus(e.target.value)}
              style={{ padding: '5px 10px', fontSize: 12, minWidth: 110 }}
            >
              <option value="all">{t('acctOps.myAudit.allStatuses')}</option>
              <option value="active">{t('acctOps.users.optActive')}</option>
              <option value="disabled">{t('acctOps.users.optDisabled')}</option>
            </select>
          </div>

          {(filterKeyword || filterVipLevel !== 'all' || filterStatus !== 'all') && (
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => {
                setFilterKeyword('')
                setFilterVipLevel('all')
                setFilterStatus('all')
              }}
              style={{ fontSize: 12, padding: '4px 8px' }}
            >
              {t('acctOps.users.resetFilter')}
            </button>
          )}
        </div>

        <div style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>
          {t('acctOps.users.filterCount', { total: users.length, shown: filteredUsers.length })}
        </div>
      </div>

      {/* 批量操作工具条 (当选中 1 位及以上用户时高亮展示) */}
      {selectedUserIds.size > 0 && (
        <div style={{
          padding: '10px 18px',
          background: 'linear-gradient(90deg, rgba(59, 130, 246, 0.12), rgba(139, 92, 246, 0.12))',
          borderRadius: 10,
          border: '1px solid rgba(59, 130, 246, 0.3)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 12,
          animation: 'fadeIn 0.2s ease',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 16 }}>📋</span>
            <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)' }}>
              {t('acctOps.users.selectedCount', { n: selectedUserIds.size })}
            </span>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => setShowBatchVipModal(true)}
              style={{ fontSize: 12, padding: '5px 14px', display: 'inline-flex', alignItems: 'center', gap: 4 }}
            >
              {t('acctOps.users.batchVipBtn')}
            </button>

            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => handleBatchToggleStatus('active')}
              style={{ fontSize: 12, padding: '5px 12px', color: '#10b981' }}
            >
              {t('acctOps.users.batchEnableBtn')}
            </button>

            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => handleBatchToggleStatus('disabled')}
              style={{ fontSize: 12, padding: '5px 12px', color: '#ef4444' }}
            >
              {t('acctOps.users.batchDisableBtn')}
            </button>

            <button
              type="button"
              className="btn btn-secondary"
              onClick={handleBatchResetQuota}
              style={{ fontSize: 12, padding: '5px 12px' }}
            >
              {t('acctOps.users.batchResetQuotaBtn')}
            </button>

            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setSelectedUserIds(new Set())}
              style={{ fontSize: 12, padding: '5px 10px', color: 'var(--fg3)' }}
            >
              {t('acctOps.users.clearSelBtn')}
            </button>
          </div>
        </div>
      )}

      {/* User Table */}
      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        <div style={{ overflowX: 'auto', width: '100%' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left', fontSize: 13 }}>
            <thead>
              <tr style={{ background: 'var(--bg-secondary, rgba(0,0,0,0.03))', borderBottom: '1px solid var(--border-color)' }}>
                {/* Checkbox Header */}
                <th style={{ padding: '12px 8px 12px 16px', width: 38, whiteSpace: 'nowrap' }}>
                  <input
                    type="checkbox"
                    checked={isAllSelected}
                    onChange={toggleSelectAll}
                    disabled={selectableUsers.length === 0}
                    title={t('acctOps.users.selectAllTitle')}
                    style={{ cursor: 'pointer' }}
                  />
                </th>
                <th style={{ padding: '12px 10px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.users.colUsername')}</th>
                <th style={{ padding: '12px 10px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.users.colRole')}</th>
                <th style={{ padding: '12px 10px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.users.colTier')}</th>
                <th style={{ padding: '12px 10px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.users.colExpire')}</th>
                <th style={{ padding: '12px 10px', fontWeight: 600, whiteSpace: 'nowrap' }} title={t('acctOps.users.colQuotaTitle')}>{t('acctOps.users.colQuota')}</th>
                <th style={{ padding: '12px 10px', fontWeight: 600, whiteSpace: 'nowrap' }} title={t('acctOps.users.colCapTitle')}>{t('acctOps.users.colCap')}</th>
                <th style={{ padding: '12px 10px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colStatus')}</th>
                <th style={{ padding: '12px 16px 12px 10px', fontWeight: 600, textAlign: 'right', whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colActions')}</th>
              </tr>
            </thead>
            <tbody>
              {filteredUsers.map((u) => {
                const isMainAdmin = u.username === 'admin' || u.id === 'admin'
                const vipLvl = u.vip_level ?? 0
                const badge = localizeVipBadge(vipLvl, u.vip_badge, u.role === 'admin')
                const isUnlimitedQuota = u.quota_daily_limit === -1 || u.role === 'admin'
                const isSelected = selectedUserIds.has(u.id)

                return (
                  <tr
                    key={u.id}
                    style={{
                      borderBottom: '1px solid var(--border-color)',
                      background: isSelected ? 'rgba(59, 130, 246, 0.05)' : undefined
                    }}
                  >
                    {/* Checkbox per row */}
                    <td style={{ padding: '12px 8px 12px 16px', whiteSpace: 'nowrap' }}>
                      <input
                        type="checkbox"
                        checked={isSelected}
                        onChange={() => toggleSelectUser(u.id)}
                        disabled={isMainAdmin}
                        style={{ cursor: isMainAdmin ? 'not-allowed' : 'pointer' }}
                        title={isMainAdmin ? t('acctOps.users.mainAdminNoBatch') : t('acctOps.users.selectUserTitle')}
                      />
                    </td>

                    {/* Username */}
                    <td style={{ padding: '12px 10px', fontWeight: 600 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <div style={{
                          width: 28,
                          height: 28,
                          flexShrink: 0,
                          borderRadius: '50%',
                          background: u.role === 'admin' ? '#8b5cf6' : '#3b82f6',
                          color: '#fff',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          fontSize: 12,
                          fontWeight: 700
                        }}>
                          {u.username.slice(0, 1).toUpperCase()}
                        </div>
                        <div style={{ minWidth: 0 }}>
                          <div style={{ maxWidth: 136, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={u.username}>
                            {u.username}
                          </div>
                          <div style={{ fontSize: 11, color: 'var(--text-muted)', maxWidth: 136, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={u.id}>
                            {u.id}
                          </div>
                        </div>
                      </div>
                    </td>

                    {/* Role */}
                    <td style={{ padding: '12px 10px', whiteSpace: 'nowrap' }}>
                      <span style={{
                        display: 'inline-block',
                        whiteSpace: 'nowrap',
                        padding: '3px 8px',
                        borderRadius: 12,
                        fontSize: 12,
                        fontWeight: 600,
                        background: u.role === 'admin' ? 'rgba(139, 92, 246, 0.15)' : 'rgba(59, 130, 246, 0.15)',
                        color: u.role === 'admin' ? '#8b5cf6' : '#3b82f6'
                      }}>
                        {u.role === 'admin' ? t('acctOps.users.sysAdminRole') : t('acctOps.users.saasMemberRole')}
                      </span>
                    </td>

                    {/* VIP Level */}
                    <td style={{ padding: '12px 10px', whiteSpace: 'nowrap' }}>
                      <span style={{
                        display: 'inline-block',
                        whiteSpace: 'nowrap',
                        padding: '3px 8px',
                        borderRadius: 12,
                        fontSize: 12,
                        fontWeight: 700,
                        background: u.role === 'admin'
                          ? 'rgba(139, 92, 246, 0.12)'
                          : vipLvl >= 3
                          ? 'rgba(168, 85, 247, 0.12)'
                          : vipLvl === 2
                          ? 'rgba(245, 158, 11, 0.12)'
                          : vipLvl === 1
                          ? 'rgba(59, 130, 246, 0.12)'
                          : 'rgba(100, 116, 139, 0.12)',
                        color: u.role === 'admin'
                          ? '#8b5cf6'
                          : vipLvl >= 3
                          ? '#9333ea'
                          : vipLvl === 2
                          ? '#d97706'
                          : vipLvl === 1
                          ? '#2563eb'
                          : '#64748b'
                      }}>
                        {badge}
                      </span>
                    </td>

                    {/* Expiration */}
                    <td style={{ padding: '12px 10px', fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>
                      {u.role === 'admin' ? (
                        <span style={{ color: '#10b981', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.pc.permanent')}</span>
                      ) : u.vip_expire_at ? (
                        <div style={{ whiteSpace: 'nowrap' }}>
                          <div>{new Date(u.vip_expire_at * 1000).toLocaleDateString(getLocaleTag())}</div>
                          <div style={{ fontSize: 11, color: (u.days_left ?? 0) <= 3 ? '#ef4444' : 'var(--fg3)', whiteSpace: 'nowrap' }}>
                            {t('acctOps.users.daysLeftShort', { n: u.days_left ?? 0 })}
                          </div>
                        </div>
                      ) : (
                        <span style={{ color: 'var(--fg3)', whiteSpace: 'nowrap' }}>{t('acctOps.users.permTrial')}</span>
                      )}
                    </td>

                    {/* Quota */}
                    <td style={{ padding: '12px 10px', whiteSpace: 'nowrap' }}>
                      {isUnlimitedQuota ? (
                        <span style={{ color: '#10b981', fontWeight: 600, fontSize: 12, whiteSpace: 'nowrap' }}>{t('acctOps.pc.unlimited')}</span>
                      ) : (
                        <div>
                          <div style={{ fontSize: 12, whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums' }}>
                            <span style={{ fontWeight: 700, color: (u.quota_daily_used ?? 0) >= (u.quota_daily_limit ?? 20) ? '#ef4444' : '#3b82f6' }}>
                              {u.quota_daily_used ?? 0}
                            </span>
                            {' / '}
                            {t('acctOps.myAudit.quotaTimes', { n: u.quota_daily_limit ?? 20 })}
                          </div>
                          <div style={{
                            width: 72,
                            height: 4,
                            borderRadius: 2,
                            background: 'var(--line)',
                            marginTop: 4,
                            overflow: 'hidden'
                          }}>
                            <div style={{
                              width: `${Math.min(100, Math.round(((u.quota_daily_used ?? 0) / (u.quota_daily_limit ?? 20)) * 100))}%`,
                              height: '100%',
                              background: (u.quota_daily_used ?? 0) >= (u.quota_daily_limit ?? 20) ? '#ef4444' : '#3b82f6'
                            }} />
                          </div>
                        </div>
                      )}
                    </td>

                    {/* Max Accounts */}
                    <td style={{ padding: '12px 10px', fontSize: 12, whiteSpace: 'nowrap' }}>
                      <strong>{u.role === 'admin' ? t('acctOps.pc.unlimited') : t('acctOps.pc.countUnit', { n: u.max_accounts ?? 1 })}</strong>
                    </td>

                    {/* Status */}
                    <td style={{ padding: '12px 10px', whiteSpace: 'nowrap' }}>
                      <span style={{
                        display: 'inline-block',
                        whiteSpace: 'nowrap',
                        padding: '3px 8px',
                        borderRadius: 12,
                        fontSize: 12,
                        fontWeight: 600,
                        background: u.status === 'active' ? 'rgba(16, 185, 129, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                        color: u.status === 'active' ? '#10b981' : '#ef4444'
                      }}>
                        {u.status === 'active' ? t('acctOps.users.stActive') : t('acctOps.pc.statusDisabled')}
                      </span>
                    </td>

                    {/* Actions */}
                    <td style={{ padding: '12px 16px 12px 10px', textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'nowrap' }}>
                        {!isMainAdmin && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => openVipModal(u)}
                            style={{ fontSize: 12, padding: '3px 8px', whiteSpace: 'nowrap' }}
                            title={t('acctOps.users.vipCfgTitle')}
                          >
                            {t('acctOps.users.vipCfgBtn')}
                          </button>
                        )}

                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => {
                            setResetTargetUser(u)
                            setResetPassword('')
                          }}
                          style={{ fontSize: 12, padding: '3px 8px', whiteSpace: 'nowrap' }}
                          title={t('acctOps.users.resetPwdTitle')}
                        >
                          {t('acctOps.users.resetPwdBtn')}
                        </button>

                        {!isMainAdmin && (
                          <button
                            type="button"
                            data-user-action-menu="true"
                            aria-haspopup="menu"
                            aria-expanded={actionMenu?.user.id === u.id}
                            className="btn btn-secondary btn-sm"
                            onClick={(e) => openRowActionMenu(u, e.currentTarget)}
                            style={{ fontSize: 12, padding: '3px 8px', whiteSpace: 'nowrap' }}
                            title={t('acctOps.users.moreTitle')}
                          >
                            {t('acctOps.acard.expandMore')}
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}

              {filteredUsers.length === 0 && (
                <tr>
                  <td colSpan={9} style={{ textAlign: 'center', padding: '36px 0', color: 'var(--text-muted)' }}>
                    {t('acctOps.users.emptyList')}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 行内更多操作下拉菜单 (Portal，不受表格横向滚动容器裁切) */}
      {pageActive && actionMenu && createPortal(
        <div
          data-user-action-menu="true"
          role="menu"
          style={{
            position: 'fixed',
            top: actionMenu.top,
            left: actionMenu.left,
            transform: actionMenu.openUp ? 'translateY(-100%)' : undefined,
            width: 148,
            zIndex: 'var(--z-modal, 1300)' as React.CSSProperties['zIndex'],
            background: 'var(--bg2)',
            border: '1px solid var(--line-strong, var(--line))',
            borderRadius: 8,
            boxShadow: '0 10px 28px rgba(0, 0, 0, 0.28)',
            padding: 4,
            display: 'flex',
            flexDirection: 'column',
            gap: 2,
          }}
        >
          <button
            type="button"
            role="menuitem"
            className="btn btn-ghost btn-sm"
            style={{ width: '100%', justifyContent: 'flex-start', padding: '6px 10px', fontSize: 12 }}
            onClick={() => {
              const target = actionMenu.user
              setActionMenu(null)
              void handleToggleRole(target)
            }}
          >
            {actionMenu.user.role === 'admin' ? t('acctOps.users.demoteBtn') : t('acctOps.users.promoteBtn')}
          </button>
          <button
            type="button"
            role="menuitem"
            className="btn btn-ghost btn-sm"
            style={{
              width: '100%',
              justifyContent: 'flex-start',
              padding: '6px 10px',
              fontSize: 12,
              color: actionMenu.user.status === 'active' ? '#f59e0b' : '#10b981',
            }}
            onClick={() => {
              const target = actionMenu.user
              setActionMenu(null)
              void handleToggleStatus(target)
            }}
          >
            {actionMenu.user.status === 'active' ? t('acctOps.users.disableBtn') : t('acctOps.users.enableBtn')}
          </button>
          <div style={{ height: 1, background: 'var(--line)', margin: '3px 6px' }} />
          <button
            type="button"
            role="menuitem"
            className="btn btn-ghost btn-sm"
            style={{
              width: '100%',
              justifyContent: 'flex-start',
              padding: '6px 10px',
              fontSize: 12,
              color: '#ef4444',
            }}
            onClick={() => {
              const target = actionMenu.user
              setActionMenu(null)
              void handleDeleteUser(target)
            }}
          >
            {t('acctOps.users.deleteBtn')}
          </button>
        </div>,
        document.body
      )}

      {/* Modal 1: 批量配置会员等级 (Batch VIP Modal) */}
      {pageActive && showBatchVipModal && createPortal(
        <div
          style={{
            position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
            background: 'rgba(15, 23, 42, 0.65)', backdropFilter: 'blur(6px)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            padding: 16, zIndex: 'var(--z-modal, 1300)' as React.CSSProperties['zIndex']
          }}
          onClick={(e) => {
            if (e.target === e.currentTarget && !batchBusy) setShowBatchVipModal(false)
          }}
        >
          <div
            className="card"
            role="dialog"
            aria-modal="true"
            aria-label={t('acctOps.users.batchModalTitle')}
            style={{
              width: 500,
              maxWidth: 'calc(100vw - 32px)',
              maxHeight: '90vh',
              overflowY: 'auto',
              padding: 24,
              background: 'var(--bg2)',
              border: '1px solid var(--line)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17, display: 'flex', alignItems: 'center', gap: 8 }}>
                <span>⭐</span> {t('acctOps.users.batchModalTitle')}
              </h3>
              <button
                type="button"
                onClick={() => setShowBatchVipModal(false)}
                style={{ background: 'none', border: 'none', fontSize: 18, cursor: 'pointer', color: 'var(--fg2)' }}
              >
                ✕
              </button>
            </div>

            <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16 }}>
              {t('acctOps.users.batchModalSub', { n: selectedUserIds.size })}
            </p>

            <form onSubmit={handleBatchSaveVip}>
              {/* VIP Level */}
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
                  {t('acctOps.users.targetTier')}
                </label>
                <select
                  className="input"
                  value={batchVipLevel}
                  onChange={(e) => {
                    const l = parseInt(e.target.value, 10)
                    setBatchVipLevel(l)
                    if (l === 0) { setBatchCustomQuota('20'); setBatchCustomMaxAccounts('1') }
                    else if (l === 1) { setBatchCustomQuota('200'); setBatchCustomMaxAccounts('5') }
                    else if (l === 2) { setBatchCustomQuota('1000'); setBatchCustomMaxAccounts('20') }
                    else if (l === 3) { setBatchCustomQuota('10000'); setBatchCustomMaxAccounts('100') }
                  }}
                  style={{ width: '100%' }}
                  disabled={batchBusy}
                >
                  <option value={0}>{t('acctOps.users.tierOpt0')}</option>
                  <option value={1}>{t('acctOps.users.tierOpt1')}</option>
                  <option value={2}>{t('acctOps.users.tierOpt2')}</option>
                  <option value={3}>{t('acctOps.users.tierOpt3')}</option>
                </select>
              </div>

              {/* Validity */}
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
                  {t('acctOps.users.durationLabel')}
                </label>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 92px), 1fr))', gap: 8, marginBottom: 8 }}>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: batchDurationDays === 30 ? 'var(--bg3)' : undefined }}
                    onClick={() => setBatchDurationDays(30)}
                  >
                    {t('acctOps.users.plus30d')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: batchDurationDays === 90 ? 'var(--bg3)' : undefined }}
                    onClick={() => setBatchDurationDays(90)}
                  >
                    {t('acctOps.users.plus90d')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: batchDurationDays === 365 ? 'var(--bg3)' : undefined }}
                    onClick={() => setBatchDurationDays(365)}
                  >
                    {t('acctOps.users.plus1y')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: batchDurationDays === 0 ? 'var(--bg3)' : undefined }}
                    onClick={() => setBatchDurationDays(0)}
                  >
                    {t('acctOps.pc.permanent')}
                  </button>
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                  {batchDurationDays === 0
                    ? t('acctOps.users.permHint')
                    : t('acctOps.users.extendDaysHint', { n: batchDurationDays })}
                </div>
              </div>

              {/* Custom Quota & Max Accounts override */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))', gap: 12, marginBottom: 14 }}>
                <div style={{ minWidth: 0 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
                    {t('acctOps.users.customDailyQuota')}
                  </label>
                  <input
                    type="number"
                    className="input"
                    value={batchCustomQuota}
                    onChange={(e) => setBatchCustomQuota(e.target.value)}
                    placeholder={t('acctOps.users.neg1UnlimitedPh')}
                    style={{ width: '100%' }}
                    disabled={batchBusy}
                  />
                </div>
                <div style={{ minWidth: 0 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
                    {t('acctOps.users.customAcctCap')}
                  </label>
                  <input
                    type="number"
                    className="input"
                    value={batchCustomMaxAccounts}
                    onChange={(e) => setBatchCustomMaxAccounts(e.target.value)}
                    placeholder={t('acctOps.users.maxAcctsPh')}
                    style={{ width: '100%' }}
                    disabled={batchBusy}
                  />
                </div>
              </div>

              {/* Reset Quota Checkbox */}
              <div style={{ marginBottom: 20 }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={batchResetTodayQuota}
                    onChange={(e) => setBatchResetTodayQuota(e.target.checked)}
                    disabled={batchBusy}
                  />
                  <span>{t('acctOps.users.batchResetQuotaChk')}</span>
                </label>
              </div>

              <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setShowBatchVipModal(false)}
                  disabled={batchBusy}
                >
                  {t('acctOps.users.cancel')}
                </button>
                <button type="submit" className="btn btn-primary" disabled={batchBusy}>
                  {batchBusy ? t('acctOps.users.batchApplying') : t('acctOps.users.batchApplyConfirm', { n: selectedUserIds.size })}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}

      {/* Modal 2: 新建用户 */}
      {pageActive && showCreateModal && createPortal(
        <div
          style={{
            position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
            background: 'rgba(15, 23, 42, 0.65)', backdropFilter: 'blur(6px)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            padding: 16, zIndex: 'var(--z-modal, 1300)' as React.CSSProperties['zIndex']
          }}
          onClick={(e) => {
            if (e.target === e.currentTarget && !createBusy) setShowCreateModal(false)
          }}
        >
          <div
            className="card"
            role="dialog"
            aria-modal="true"
            aria-label={t('acctOps.users.createModalTitle')}
            style={{
              width: 440,
              maxWidth: 'calc(100vw - 32px)',
              maxHeight: '90vh',
              overflowY: 'auto',
              padding: 24,
              background: 'var(--bg2)',
              border: '1px solid var(--line)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17 }}>{t('acctOps.users.createModalTitle')}</h3>
              <button
                type="button"
                onClick={() => setShowCreateModal(false)}
                style={{ background: 'none', border: 'none', fontSize: 18, cursor: 'pointer', color: 'var(--fg2)' }}
              >
                ✕
              </button>
            </div>

            <form onSubmit={handleCreateUser}>
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.users.colUsername')}</label>
                <input
                  type="text"
                  className="input"
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                  placeholder={t('acctOps.users.usernamePh')}
                  required
                  style={{ width: '100%' }}
                />
              </div>

              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.users.initPwdLabel')}</label>
                <input
                  type="password"
                  className="input"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder={t('acctOps.users.initPwdPh')}
                  required
                  style={{ width: '100%' }}
                />
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 160px), 1fr))', gap: 12, marginBottom: 14 }}>
                <div style={{ minWidth: 0 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.users.userRoleLabel')}</label>
                  <select
                    className="input"
                    value={newRole}
                    onChange={(e) => setNewRole(e.target.value as any)}
                    style={{ width: '100%' }}
                  >
                    <option value="user">{t('acctOps.users.saasMemberRole')}</option>
                    <option value="admin">{t('acctOps.users.roleAdminOpt')}</option>
                  </select>
                </div>
                <div style={{ minWidth: 0 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.users.initVipLabel')}</label>
                  <select
                    className="input"
                    value={newVipLevel}
                    onChange={(e) => setNewVipLevel(parseInt(e.target.value, 10))}
                    style={{ width: '100%' }}
                  >
                    <option value={0}>{t('acctOps.pc.vip0Edition')}</option>
                    <option value={1}>{t('acctOps.users.vip1Short')}</option>
                    <option value={2}>{t('acctOps.users.vip2Short')}</option>
                    <option value={3}>{t('acctOps.users.vip3Short')}</option>
                  </select>
                </div>
              </div>

              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.users.vipDaysLabel')}</label>
                <input
                  type="number"
                  className="input"
                  value={newVipDays}
                  onChange={(e) => setNewVipDays(parseInt(e.target.value, 10) || 0)}
                  placeholder={t('acctOps.users.zeroPermPh')}
                  style={{ width: '100%' }}
                />
              </div>

              <div style={{ marginBottom: 20 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.users.noteLabel')}</label>
                <input
                  type="text"
                  className="input"
                  value={newNote}
                  onChange={(e) => setNewNote(e.target.value)}
                  placeholder={t('acctOps.users.notePh')}
                  style={{ width: '100%' }}
                />
              </div>

              <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setShowCreateModal(false)}
                  disabled={createBusy}
                >
                  {t('acctOps.users.cancel')}
                </button>
                <button type="submit" className="btn btn-primary" disabled={createBusy}>
                  {createBusy ? t('acctOps.users.creating') : t('acctOps.users.createNow')}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}

      {/* Modal 3: 单个用户重置密码 */}
      {pageActive && resetTargetUser && createPortal(
        <div
          style={{
            position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
            background: 'rgba(15, 23, 42, 0.65)', backdropFilter: 'blur(6px)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            padding: 16, zIndex: 'var(--z-modal, 1300)' as React.CSSProperties['zIndex']
          }}
          onClick={(e) => {
            if (e.target === e.currentTarget && !resetBusy) setResetTargetUser(null)
          }}
        >
          <div
            className="card"
            role="dialog"
            aria-modal="true"
            aria-label={t('acctOps.users.resetModalTitle')}
            style={{
              width: 400,
              maxWidth: 'calc(100vw - 32px)',
              maxHeight: '90vh',
              overflowY: 'auto',
              padding: 24,
              background: 'var(--bg2)',
              border: '1px solid var(--line)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17 }}>{t('acctOps.users.resetModalTitle')}</h3>
              <button
                type="button"
                onClick={() => setResetTargetUser(null)}
                style={{ background: 'none', border: 'none', fontSize: 18, cursor: 'pointer', color: 'var(--fg2)' }}
              >
                ✕
              </button>
            </div>

            <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16 }}>
              {t('acctOps.users.resetForTenant', { name: resetTargetUser.username })}
            </p>

            <form onSubmit={handleResetPassword}>
              <div style={{ marginBottom: 20 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.users.newPwdLabel')}</label>
                <input
                  type="password"
                  className="input"
                  value={resetPassword}
                  onChange={(e) => setResetPassword(e.target.value)}
                  placeholder={t('acctOps.users.newPwdPh')}
                  required
                  style={{ width: '100%' }}
                />
              </div>

              <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setResetTargetUser(null)}
                  disabled={resetBusy}
                >
                  {t('acctOps.users.cancel')}
                </button>
                <button type="submit" className="btn btn-primary" disabled={resetBusy}>
                  {resetBusy ? t('acctOps.users.resetting') : t('acctOps.users.confirmReset')}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}

      {/* Modal 4: 单个用户 VIP 配置 */}
      {pageActive && vipTargetUser && createPortal(
        <div
          style={{
            position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
            background: 'rgba(15, 23, 42, 0.65)', backdropFilter: 'blur(6px)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            padding: 16, zIndex: 'var(--z-modal, 1300)' as React.CSSProperties['zIndex']
          }}
          onClick={(e) => {
            if (e.target === e.currentTarget && !vipBusy) setVipTargetUser(null)
          }}
        >
          <div
            className="card"
            role="dialog"
            aria-modal="true"
            aria-label={t('acctOps.users.vipModalTitle')}
            style={{
              width: 480,
              maxWidth: 'calc(100vw - 32px)',
              maxHeight: '90vh',
              overflowY: 'auto',
              padding: 24,
              background: 'var(--bg2)',
              border: '1px solid var(--line)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17, display: 'flex', alignItems: 'center', gap: 8 }}>
                <span>💎</span> {t('acctOps.users.vipModalTitle')}
              </h3>
              <button
                type="button"
                onClick={() => setVipTargetUser(null)}
                style={{ background: 'none', border: 'none', fontSize: 18, cursor: 'pointer', color: 'var(--fg2)' }}
              >
                ✕
              </button>
            </div>

            <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16 }}>
              {t('acctOps.users.currConfigTenant', { name: vipTargetUser.username, id: vipTargetUser.id })}
            </p>

            <form onSubmit={handleSaveVip}>
              {/* VIP Level selector */}
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
                  {t('acctOps.users.colTier')}
                </label>
                <select
                  className="input"
                  value={vipLevel}
                  onChange={(e) => {
                    const l = parseInt(e.target.value, 10)
                    setVipLevel(l)
                    if (l === 0) { setCustomQuota('20'); setCustomMaxAccounts('1') }
                    else if (l === 1) { setCustomQuota('200'); setCustomMaxAccounts('5') }
                    else if (l === 2) { setCustomQuota('1000'); setCustomMaxAccounts('20') }
                    else if (l === 3) { setCustomQuota('10000'); setCustomMaxAccounts('100') }
                  }}
                  style={{ width: '100%' }}
                  disabled={vipBusy}
                >
                  <option value={0}>{t('acctOps.users.tierOpt0')}</option>
                  <option value={1}>{t('acctOps.users.tierOpt1')}</option>
                  <option value={2}>{t('acctOps.users.tierOpt2')}</option>
                  <option value={3}>{t('acctOps.users.tierOpt3')}</option>
                </select>
              </div>

              {/* Quick Validity Extension */}
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
                  {t('acctOps.users.durationLabel')}
                </label>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 92px), 1fr))', gap: 8, marginBottom: 8 }}>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: vipDurationDays === 30 ? 'var(--bg3)' : undefined }}
                    onClick={() => setVipDurationDays(30)}
                  >
                    {t('acctOps.users.plus30d')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: vipDurationDays === 90 ? 'var(--bg3)' : undefined }}
                    onClick={() => setVipDurationDays(90)}
                  >
                    {t('acctOps.users.plus90d')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: vipDurationDays === 365 ? 'var(--bg3)' : undefined }}
                    onClick={() => setVipDurationDays(365)}
                  >
                    {t('acctOps.users.plus1y')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: vipDurationDays === 0 ? 'var(--bg3)' : undefined }}
                    onClick={() => setVipDurationDays(0)}
                  >
                    {t('acctOps.pc.permanent')}
                  </button>
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                  {vipDurationDays === 0
                    ? t('acctOps.users.permHint')
                    : t('acctOps.users.extendDaysHint', { n: vipDurationDays })}
                </div>
              </div>

              {/* Custom Quota & Max Accounts override */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))', gap: 12, marginBottom: 14 }}>
                <div style={{ minWidth: 0 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
                    {t('acctOps.users.customDailyQuota')}
                  </label>
                  <input
                    type="number"
                    className="input"
                    value={customQuota}
                    onChange={(e) => setCustomQuota(e.target.value)}
                    placeholder={t('acctOps.users.neg1UnlimitedPh')}
                    style={{ width: '100%' }}
                    disabled={vipBusy}
                  />
                </div>
                <div style={{ minWidth: 0 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
                    {t('acctOps.users.customAcctCap')}
                  </label>
                  <input
                    type="number"
                    className="input"
                    value={customMaxAccounts}
                    onChange={(e) => setCustomMaxAccounts(e.target.value)}
                    placeholder={t('acctOps.users.maxAcctsPh')}
                    style={{ width: '100%' }}
                    disabled={vipBusy}
                  />
                </div>
              </div>

              {/* Reset Quota Checkbox */}
              <div style={{ marginBottom: 20 }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={resetTodayQuota}
                    onChange={(e) => setResetTodayQuota(e.target.checked)}
                    disabled={vipBusy}
                  />
                  <span>{t('acctOps.users.resetQuotaSingleChk', { used: vipTargetUser.quota_daily_used ?? 0 })}</span>
                </label>
              </div>

              <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setVipTargetUser(null)}
                  disabled={vipBusy}
                >
                  {t('acctOps.users.cancel')}
                </button>
                <button type="submit" className="btn btn-primary" disabled={vipBusy}>
                  {vipBusy ? t('acctOps.users.saving') : t('acctOps.users.saveVipCfg')}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}
    </div>
  )
}
