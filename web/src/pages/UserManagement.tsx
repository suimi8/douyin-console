import React, { useEffect, useState, useCallback, useMemo } from 'react'
import { createPortal } from 'react-dom'
import { api, ApiError } from '../api'
import type { SaaSUser } from '../types'
import { useAuth } from '../AuthContext'
import PageSettings from '../components/settings/PageSettings'
import { toast } from '../components/Toast'

export default function UserManagement() {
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
        setError('获取用户列表失败')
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
      setSuccess(`已成功为 ${res.success_count || selectedUserIds.size} 位用户批量调整会员等级！`)
      setTimeout(() => setSuccess(null), 3500)
      fetchUsers()
    } catch (err) {
      if (err instanceof ApiError) setError(err.message)
      else setError('批量更新会员等级失败')
    } finally {
      setBatchBusy(false)
    }
  }

  // 批量更改状态 (启用 / 禁用)
  const handleBatchToggleStatus = async (status: 'active' | 'disabled') => {
    if (!selectedUserIds.size) return
    const count = selectedUserIds.size
    const actionLabel = status === 'active' ? '启用' : '禁用'
    if (!confirm(`确认要批量 [${actionLabel}] 选中的 ${count} 位用户吗？`)) return

    try {
      const res = await api.post<{ ok: boolean; success_count: number }>('/api/admin/users/batch_status', {
        user_ids: Array.from(selectedUserIds),
        status,
      })
      setSelectedUserIds(new Set())
      setSuccess(`已成功批量${actionLabel} ${res.success_count || count} 位用户！`)
      setTimeout(() => setSuccess(null), 3500)
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : `批量${actionLabel}失败`)
    }
  }

  // 批量重置配额
  const handleBatchResetQuota = async () => {
    if (!selectedUserIds.size) return
    const count = selectedUserIds.size
    if (!confirm(`确认要将选中的 ${count} 位用户的今日已用配额清零吗？`)) return

    try {
      const res = await api.post<{ ok: boolean; success_count: number }>('/api/admin/users/batch_reset_quota', {
        user_ids: Array.from(selectedUserIds),
      })
      setSuccess(`已成功为 ${res.success_count || count} 位用户重置今日配额！`)
      setTimeout(() => setSuccess(null), 3500)
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : '批量重置配额失败')
    }
  }

  // 单个用户创建
  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!newUsername.trim() || !newPassword.trim()) {
      setError('用户名和密码不能为空')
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
      setSuccess('租户用户及初始会员等级创建成功')
      setTimeout(() => setSuccess(null), 3000)
      fetchUsers()
    } catch (err) {
      if (err instanceof ApiError) setError(err.message)
      else setError('创建用户失败')
    } finally {
      setCreateBusy(false)
    }
  }

  const handleToggleStatus = async (target: SaaSUser) => {
    const nextStatus = target.status === 'active' ? 'disabled' : 'active'
    if (target.username === 'admin' || target.id === 'admin') {
      toast.warn('系统主管理员不能被禁用')
      return
    }
    if (!confirm(`确认要将用户 "${target.username}" 的状态改为 [${nextStatus === 'active' ? '正常' : '禁用'}] 吗？`)) {
      return
    }
    try {
      await api.patch(`/api/admin/users/${target.id}`, { status: nextStatus })
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : '更新用户状态失败')
    }
  }

  const handleToggleRole = async (target: SaaSUser) => {
    const nextRole = target.role === 'admin' ? 'user' : 'admin'
    if (target.username === 'admin' || target.id === 'admin') {
      toast.warn('系统主管理员角色不可更改')
      return
    }
    if (!confirm(`确认要将用户 "${target.username}" 的角色更改为 [${nextRole === 'admin' ? '管理员' : '普通会员'}] 吗？`)) {
      return
    }
    try {
      await api.patch(`/api/admin/users/${target.id}`, { role: nextRole })
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : '更新用户角色失败')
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
      setSuccess(`已成功为 "${resetTargetUser.username}" 重置密码`)
      setTimeout(() => setSuccess(null), 3000)
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : '重置密码失败')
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
      setSuccess(`用户 "${vipTargetUser.username}" 的会员特权与配额配置已更新`)
      setTimeout(() => setSuccess(null), 3000)
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : '更新会员配置失败')
    } finally {
      setVipBusy(false)
    }
  }

  const handleDeleteUser = async (target: SaaSUser) => {
    if (target.username === 'admin' || target.id === 'admin') {
      toast.warn('系统主管理员不可删除')
      return
    }
    if (!confirm(`危险操作！确认要彻底删除用户 "${target.username}" 吗？该用户名下的所有抖音账号数据也将被同步清理！`)) {
      return
    }
    try {
      await api.delete(`/api/admin/users/${target.id}`)
      setSuccess(`用户 "${target.username}" 已被删除`)
      setTimeout(() => setSuccess(null), 3000)
      fetchUsers()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : '删除用户失败')
    }
  }

  if (currentUser?.role !== 'admin') {
    return (
      <div className="card" style={{ padding: 32, textAlign: 'center' }}>
        <h3>权限不足</h3>
        <p style={{ color: 'var(--text-muted)' }}>只有系统管理员 (admin) 拥有权限访问租户会员管控后台。</p>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* Top Banner */}
      <div className="card" style={{ padding: '20px 24px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 16 }}>
        <div>
          <h2 style={{ margin: '0 0 6px', fontSize: 20, fontWeight: 700 }}>
            SaaS 租户与会员管理
          </h2>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted)' }}>
            严格多租户数据隔离 · 四级 VIP 会员体系与特权配额管控 · 支持批量改级、状态启停与配额重置
          </p>
        </div>
        <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
          <PageSettings
            prefixes={['guest.']}
            buttonLabel="⚙️ 游客试用参数"
            buttonKind="default"
            title="游客与试用模式设置"
          />
          <button className="btn btn-secondary" onClick={fetchUsers} disabled={loading}>
            {loading ? '刷新中...' : '刷新列表'}
          </button>
          <button className="btn btn-primary" onClick={() => setShowCreateModal(true)}>
            + 新建租户用户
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
              placeholder="🔍 搜索租户用户名、ID、备注..."
              style={{ width: '100%', padding: '6px 12px', fontSize: 13 }}
            />
          </div>

          {/* 会员等级筛选 */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>会员等级:</span>
            <select
              className="input"
              value={filterVipLevel}
              onChange={(e) => setFilterVipLevel(e.target.value)}
              style={{ padding: '5px 10px', fontSize: 12, minWidth: 140 }}
            >
              <option value="all">全部会员等级</option>
              <option value="0">🌱 VIP0 免费体验版</option>
              <option value="1">⭐ VIP1 创作者专业版</option>
              <option value="2">💎 VIP2 团队旗舰版</option>
              <option value="3">👑 VIP3 企业独享版</option>
              <option value="admin">🛡️ 系统主管理员</option>
            </select>
          </div>

          {/* 状态筛选 */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>账号状态:</span>
            <select
              className="input"
              value={filterStatus}
              onChange={(e) => setFilterStatus(e.target.value)}
              style={{ padding: '5px 10px', fontSize: 12, minWidth: 110 }}
            >
              <option value="all">全部状态</option>
              <option value="active">正常 (active)</option>
              <option value="disabled">已禁用 (disabled)</option>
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
              重置筛选
            </button>
          )}
        </div>

        <div style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>
          共 <strong>{users.length}</strong> 位租户，当前筛选出 <strong>{filteredUsers.length}</strong> 位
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
              已选中 <span style={{ color: '#3b82f6', fontSize: 15 }}>{selectedUserIds.size}</span> 位租户用户
            </span>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => setShowBatchVipModal(true)}
              style={{ fontSize: 12, padding: '5px 14px', display: 'inline-flex', alignItems: 'center', gap: 4 }}
            >
              ⭐ 批量配置会员等级
            </button>

            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => handleBatchToggleStatus('active')}
              style={{ fontSize: 12, padding: '5px 12px', color: '#10b981' }}
            >
              ✅ 批量启用
            </button>

            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => handleBatchToggleStatus('disabled')}
              style={{ fontSize: 12, padding: '5px 12px', color: '#ef4444' }}
            >
              ⛔ 批量禁用
            </button>

            <button
              type="button"
              className="btn btn-secondary"
              onClick={handleBatchResetQuota}
              style={{ fontSize: 12, padding: '5px 12px' }}
            >
              🔄 批量重置配额
            </button>

            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setSelectedUserIds(new Set())}
              style={{ fontSize: 12, padding: '5px 10px', color: 'var(--fg3)' }}
            >
              ✕ 取消全选
            </button>
          </div>
        </div>
      )}

      {/* User Table */}
      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left', fontSize: 13 }}>
          <thead>
            <tr style={{ background: 'var(--bg-secondary, rgba(0,0,0,0.03))', borderBottom: '1px solid var(--border-color)' }}>
              {/* Checkbox Header */}
              <th style={{ padding: '14px 12px 14px 18px', width: 40 }}>
                <input
                  type="checkbox"
                  checked={isAllSelected}
                  onChange={toggleSelectAll}
                  disabled={selectableUsers.length === 0}
                  title="全选/取消全选筛选结果 (排除管理员)"
                  style={{ cursor: 'pointer' }}
                />
              </th>
              <th style={{ padding: '14px 12px', fontWeight: 600 }}>用户名</th>
              <th style={{ padding: '14px 12px', fontWeight: 600 }}>角色</th>
              <th style={{ padding: '14px 12px', fontWeight: 600 }}>会员等级</th>
              <th style={{ padding: '14px 12px', fontWeight: 600 }}>到期时间</th>
              <th style={{ padding: '14px 12px', fontWeight: 600 }}>今日解析额度</th>
              <th style={{ padding: '14px 12px', fontWeight: 600 }}>账号托管上限</th>
              <th style={{ padding: '14px 12px', fontWeight: 600 }}>状态</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, textAlign: 'right' }}>操作</th>
            </tr>
          </thead>
          <tbody>
            {filteredUsers.map((u) => {
              const isMainAdmin = u.username === 'admin' || u.id === 'admin'
              const vipLvl = u.vip_level ?? 0
              const badge = u.vip_badge || (u.role === 'admin' ? '👑 管理员' : 'VIP0 体验')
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
                  <td style={{ padding: '14px 12px 14px 18px' }}>
                    <input
                      type="checkbox"
                      checked={isSelected}
                      onChange={() => toggleSelectUser(u.id)}
                      disabled={isMainAdmin}
                      style={{ cursor: isMainAdmin ? 'not-allowed' : 'pointer' }}
                      title={isMainAdmin ? '主管理员账号不可批量操作' : '选择用户'}
                    />
                  </td>

                  {/* Username */}
                  <td style={{ padding: '14px 12px', fontWeight: 600 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <div style={{
                        width: 28,
                        height: 28,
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
                      <div>
                        {u.username}
                        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>{u.id}</div>
                      </div>
                    </div>
                  </td>

                  {/* Role */}
                  <td style={{ padding: '14px 12px' }}>
                    <span style={{
                      padding: '3px 8px',
                      borderRadius: 12,
                      fontSize: 12,
                      fontWeight: 600,
                      background: u.role === 'admin' ? 'rgba(139, 92, 246, 0.15)' : 'rgba(59, 130, 246, 0.15)',
                      color: u.role === 'admin' ? '#8b5cf6' : '#3b82f6'
                    }}>
                      {u.role === 'admin' ? '系统管理员' : 'SaaS 会员'}
                    </span>
                  </td>

                  {/* VIP Level */}
                  <td style={{ padding: '14px 12px' }}>
                    <span style={{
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
                  <td style={{ padding: '14px 12px', fontSize: 12, color: 'var(--fg2)' }}>
                    {u.role === 'admin' ? (
                      <span style={{ color: '#10b981', fontWeight: 600 }}>永久有效</span>
                    ) : u.vip_expire_at ? (
                      <div>
                        <div>{new Date(u.vip_expire_at * 1000).toLocaleDateString()}</div>
                        <div style={{ fontSize: 11, color: (u.days_left ?? 0) <= 3 ? '#ef4444' : 'var(--fg3)' }}>
                          剩余 {u.days_left ?? 0} 天
                        </div>
                      </div>
                    ) : (
                      <span style={{ color: 'var(--fg3)' }}>永久体验</span>
                    )}
                  </td>

                  {/* Quota */}
                  <td style={{ padding: '14px 12px' }}>
                    {isUnlimitedQuota ? (
                      <span style={{ color: '#10b981', fontWeight: 600, fontSize: 12 }}>无限制</span>
                    ) : (
                      <div>
                        <div style={{ fontSize: 12 }}>
                          <span style={{ fontWeight: 700, color: (u.quota_daily_used ?? 0) >= (u.quota_daily_limit ?? 20) ? '#ef4444' : '#3b82f6' }}>
                            {u.quota_daily_used ?? 0}
                          </span>
                          {' / '}
                          {u.quota_daily_limit ?? 20} 次
                        </div>
                        <div style={{
                          width: 80,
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
                  <td style={{ padding: '14px 12px', fontSize: 12 }}>
                    <strong>{u.role === 'admin' ? '无限制' : `${u.max_accounts ?? 1} 个`}</strong>
                  </td>

                  {/* Status */}
                  <td style={{ padding: '14px 12px' }}>
                    <span style={{
                      padding: '3px 8px',
                      borderRadius: 12,
                      fontSize: 12,
                      fontWeight: 600,
                      background: u.status === 'active' ? 'rgba(16, 185, 129, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                      color: u.status === 'active' ? '#10b981' : '#ef4444'
                    }}>
                      {u.status === 'active' ? '正常' : '已禁用'}
                    </span>
                  </td>

                  {/* Actions */}
                  <td style={{ padding: '14px 18px', textAlign: 'right' }}>
                    <div style={{ display: 'inline-flex', gap: 6 }}>
                      {!isMainAdmin && (
                        <button
                          type="button"
                          className="btn btn-secondary"
                          onClick={() => openVipModal(u)}
                          style={{ fontSize: 11, padding: '3px 8px' }}
                          title="配置该用户的 VIP 等级、配额与到期时间"
                        >
                          💎 会员配置
                        </button>
                      )}

                      <button
                        type="button"
                        className="btn btn-secondary"
                        onClick={() => {
                          setResetTargetUser(u)
                          setResetPassword('')
                        }}
                        style={{ fontSize: 11, padding: '3px 8px' }}
                        title="为该用户重置密码"
                      >
                        🔑 重置密码
                      </button>

                      {!isMainAdmin && (
                        <>
                          <button
                            type="button"
                            className="btn btn-secondary"
                            onClick={() => handleToggleRole(u)}
                            style={{ fontSize: 11, padding: '3px 8px' }}
                            title="切换管理员/普通会员角色"
                          >
                            {u.role === 'admin' ? '降为会员' : '设为管理'}
                          </button>

                          <button
                            type="button"
                            className="btn btn-secondary"
                            onClick={() => handleToggleStatus(u)}
                            style={{
                              fontSize: 11,
                              padding: '3px 8px',
                              color: u.status === 'active' ? '#ef4444' : '#10b981'
                            }}
                            title={u.status === 'active' ? '禁用该账号' : '恢复启用'}
                          >
                            {u.status === 'active' ? '禁用' : '启用'}
                          </button>

                          <button
                            type="button"
                            className="btn btn-danger"
                            onClick={() => handleDeleteUser(u)}
                            style={{ fontSize: 11, padding: '3px 8px' }}
                            title="彻底删除该用户"
                          >
                            删除
                          </button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              )
            })}

            {filteredUsers.length === 0 && (
              <tr>
                <td colSpan={9} style={{ textAlign: 'center', padding: '36px 0', color: 'var(--text-muted)' }}>
                  没有找到符合条件的租户用户
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {/* Modal 1: 批量配置会员等级 (Batch VIP Modal) */}
      {showBatchVipModal && createPortal(
        <div style={{
          position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
          background: 'rgba(15, 23, 42, 0.65)', backdropFilter: 'blur(6px)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 999999
        }}>
          <div className="card" style={{ width: 500, padding: 24, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17, display: 'flex', alignItems: 'center', gap: 8 }}>
                <span>⭐</span> 批量配置会员等级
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
              当前已选中 <strong style={{ color: '#3b82f6' }}>{selectedUserIds.size}</strong> 位租户用户，即将批量应用以下会员规则：
            </p>

            <form onSubmit={handleBatchSaveVip}>
              {/* VIP Level */}
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
                  目标会员等级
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
                  <option value={0}>🌱 免费体验版 (VIP0 · 20次/天 · 1号)</option>
                  <option value={1}>⭐ 创作者专业版 (VIP1 · 200次/天 · 5号)</option>
                  <option value={2}>💎 专业机构工作室版 (VIP2 · 1000次/天 · 20号)</option>
                  <option value={3}>👑 企业旗舰独享版 (VIP3 · 10000次/天 · 100号)</option>
                </select>
              </div>

              {/* Validity */}
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
                  有效期设定
                </label>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 8, marginBottom: 8 }}>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: batchDurationDays === 30 ? 'var(--bg3)' : undefined }}
                    onClick={() => setBatchDurationDays(30)}
                  >
                    +30 天
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: batchDurationDays === 90 ? 'var(--bg3)' : undefined }}
                    onClick={() => setBatchDurationDays(90)}
                  >
                    +90 天
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: batchDurationDays === 365 ? 'var(--bg3)' : undefined }}
                    onClick={() => setBatchDurationDays(365)}
                  >
                    +1 年
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: batchDurationDays === 0 ? 'var(--bg3)' : undefined }}
                    onClick={() => setBatchDurationDays(0)}
                  >
                    永久有效
                  </button>
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                  {batchDurationDays === 0
                    ? '将设为永久有效，无到期时间。'
                    : `从当前时间顺延 ${batchDurationDays} 天。`}
                </div>
              </div>

              {/* Custom Quota & Max Accounts override */}
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 14 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
                    自定义每日解析额度
                  </label>
                  <input
                    type="number"
                    className="input"
                    value={batchCustomQuota}
                    onChange={(e) => setBatchCustomQuota(e.target.value)}
                    placeholder="-1 表示无限次"
                    style={{ width: '100%' }}
                    disabled={batchBusy}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
                    自定义账号托管上限
                  </label>
                  <input
                    type="number"
                    className="input"
                    value={batchCustomMaxAccounts}
                    onChange={(e) => setBatchCustomMaxAccounts(e.target.value)}
                    placeholder="最大允许绑定账号数"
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
                  <span>同时将所选用户今日已消耗配额立即清零</span>
                </label>
              </div>

              <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setShowBatchVipModal(false)}
                  disabled={batchBusy}
                >
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={batchBusy}>
                  {batchBusy ? '批量应用中...' : `确认批量应用 (${selectedUserIds.size} 人)`}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}

      {/* Modal 2: 新建用户 */}
      {showCreateModal && createPortal(
        <div style={{
          position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
          background: 'rgba(15, 23, 42, 0.65)', backdropFilter: 'blur(6px)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 999999
        }}>
          <div className="card" style={{ width: 440, padding: 24, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17 }}>新建 SaaS 租户账号</h3>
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
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>用户名</label>
                <input
                  type="text"
                  className="input"
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                  placeholder="租户登录账号"
                  required
                  style={{ width: '100%' }}
                />
              </div>

              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>初始密码</label>
                <input
                  type="password"
                  className="input"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder="至少 6 位安全密码"
                  required
                  style={{ width: '100%' }}
                />
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 14 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>用户角色</label>
                  <select
                    className="input"
                    value={newRole}
                    onChange={(e) => setNewRole(e.target.value as any)}
                    style={{ width: '100%' }}
                  >
                    <option value="user">SaaS 会员</option>
                    <option value="admin">管理员 (Admin)</option>
                  </select>
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>初始 VIP 等级</label>
                  <select
                    className="input"
                    value={newVipLevel}
                    onChange={(e) => setNewVipLevel(parseInt(e.target.value, 10))}
                    style={{ width: '100%' }}
                  >
                    <option value={0}>VIP0 体验版</option>
                    <option value={1}>VIP1 创作者专业版</option>
                    <option value={2}>VIP2 团队旗舰版</option>
                    <option value={3}>VIP3 企业独享版</option>
                  </select>
                </div>
              </div>

              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>VIP 有效期天数</label>
                <input
                  type="number"
                  className="input"
                  value={newVipDays}
                  onChange={(e) => setNewVipDays(parseInt(e.target.value, 10) || 0)}
                  placeholder="0 表示永久"
                  style={{ width: '100%' }}
                />
              </div>

              <div style={{ marginBottom: 20 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>备注说明</label>
                <input
                  type="text"
                  className="input"
                  value={newNote}
                  onChange={(e) => setNewNote(e.target.value)}
                  placeholder="例如: 某某客户定制账号"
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
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={createBusy}>
                  {createBusy ? '创建中...' : '立即创建'}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}

      {/* Modal 3: 单个用户重置密码 */}
      {resetTargetUser && createPortal(
        <div style={{
          position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
          background: 'rgba(15, 23, 42, 0.65)', backdropFilter: 'blur(6px)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 999999
        }}>
          <div className="card" style={{ width: 400, padding: 24, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17 }}>重置用户密码</h3>
              <button
                type="button"
                onClick={() => setResetTargetUser(null)}
                style={{ background: 'none', border: 'none', fontSize: 18, cursor: 'pointer', color: 'var(--fg2)' }}
              >
                ✕
              </button>
            </div>

            <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16 }}>
              正在为租户 <strong>{resetTargetUser.username}</strong> 重置密码：
            </p>

            <form onSubmit={handleResetPassword}>
              <div style={{ marginBottom: 20 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>新密码</label>
                <input
                  type="password"
                  className="input"
                  value={resetPassword}
                  onChange={(e) => setResetPassword(e.target.value)}
                  placeholder="输入不少于 6 位的新密码"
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
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={resetBusy}>
                  {resetBusy ? '重置中...' : '确认重置'}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}

      {/* Modal 4: 单个用户 VIP 配置 */}
      {vipTargetUser && createPortal(
        <div style={{
          position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
          background: 'rgba(15, 23, 42, 0.65)', backdropFilter: 'blur(6px)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 999999
        }}>
          <div className="card" style={{ width: 480, padding: 24, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17, display: 'flex', alignItems: 'center', gap: 8 }}>
                <span>💎</span> 会员特权与配额配置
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
              当前配置租户: <strong>{vipTargetUser.username}</strong> ({vipTargetUser.id})
            </p>

            <form onSubmit={handleSaveVip}>
              {/* VIP Level selector */}
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
                  会员等级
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
                  <option value={0}>🌱 免费体验版 (VIP0 · 20次/天 · 1号)</option>
                  <option value={1}>⭐ 创作者专业版 (VIP1 · 200次/天 · 5号)</option>
                  <option value={2}>💎 专业机构工作室版 (VIP2 · 1000次/天 · 20号)</option>
                  <option value={3}>👑 企业旗舰独享版 (VIP3 · 10000次/天 · 100号)</option>
                </select>
              </div>

              {/* Quick Validity Extension */}
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
                  有效期设定
                </label>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 8, marginBottom: 8 }}>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: vipDurationDays === 30 ? 'var(--bg3)' : undefined }}
                    onClick={() => setVipDurationDays(30)}
                  >
                    +30 天
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: vipDurationDays === 90 ? 'var(--bg3)' : undefined }}
                    onClick={() => setVipDurationDays(90)}
                  >
                    +90 天
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: vipDurationDays === 365 ? 'var(--bg3)' : undefined }}
                    onClick={() => setVipDurationDays(365)}
                  >
                    +1 年
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '4px 0', background: vipDurationDays === 0 ? 'var(--bg3)' : undefined }}
                    onClick={() => setVipDurationDays(0)}
                  >
                    永久有效
                  </button>
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                  {vipDurationDays === 0
                    ? '将设为永久有效，无到期时间。'
                    : `从当前时间顺延 ${vipDurationDays} 天。`}
                </div>
              </div>

              {/* Custom Quota & Max Accounts override */}
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 14 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
                    自定义每日解析额度
                  </label>
                  <input
                    type="number"
                    className="input"
                    value={customQuota}
                    onChange={(e) => setCustomQuota(e.target.value)}
                    placeholder="-1 表示无限次"
                    style={{ width: '100%' }}
                    disabled={vipBusy}
                  />
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
                    自定义账号托管上限
                  </label>
                  <input
                    type="number"
                    className="input"
                    value={customMaxAccounts}
                    onChange={(e) => setCustomMaxAccounts(e.target.value)}
                    placeholder="最大允许绑定账号数"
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
                  <span>立即将今日已用配额清零 (当前已用: {vipTargetUser.quota_daily_used ?? 0} 次)</span>
                </label>
              </div>

              <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setVipTargetUser(null)}
                  disabled={vipBusy}
                >
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={vipBusy}>
                  {vipBusy ? '保存中...' : '保存会员配置'}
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
