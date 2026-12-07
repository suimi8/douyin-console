// 分类面板 + 字段编辑器 + 每项设置悬浮 `?` 提示气泡 + 恢复默认对话框。
// 字段类型判定容错: type 缺失或换名时按 value 的运行时类型兜底。

import type { Dispatch, ReactNode, SetStateAction } from 'react'
import { ApiError } from '../../api'
import { getLang, t } from '../../i18n'
import {
  Badge,
  Button,
  Card,
  Confirm,
  ErrorBox,
  Field,
  Input,
  Mono,
  Select,
  Toggle,
} from '../ui'
import { HelpTip, riskOf } from '../SecuritySwitches'
import type { SettingsPanelCategory, SettingsPanelField } from '../SecuritySwitches'
import { ENUM_OPTIONS, fieldLabel, fieldTooltip, isStringList, kindOf, toText } from './shared'
import type { SettingValue } from './shared'

/** 值特别长的字符串字段跨整行, 避免输入框被压成一两个字宽。 */
export function isWideText(v: unknown): boolean {
  return typeof v === 'string' && v.length > 24
}

// ---------------------------------------------------------------- 设置项悬浮 `?` 提示

/**
 * 挂在每一项设置标签旁的小 `?` 悬浮提示组件。
 * 同时生效于系统设置页 (Settings.tsx) 与全部工具页的 <PageSettings> 弹窗。
 */
export function SettingHelpTip(props: {
  field: SettingsPanelField
  hint?: string
}) {
  const f = props.field
  const en = getLang() === 'en'
  const label = fieldLabel(f.path, f.key)
  const hint = props.hint || fieldTooltip(f.path) || (en ? 'No description available.' : '暂无说明')
  const enumVals = ENUM_OPTIONS[f.path]
  const hasRange = f.min !== null && f.min !== undefined

  const metaParts: string[] = [f.path, `type=${f.type ?? kindOf(f)}`]
  if (hasRange) {
    metaParts.push(en ? `range: ${f.min} ~ ${f.max ?? '∞'}` : `范围: ${f.min} ~ ${f.max ?? '不限'}`)
  }
  if (enumVals?.length) {
    metaParts.push(en ? `values: ${enumVals.join(' | ')}` : `可选值: ${enumVals.join(' | ')}`)
  }

  return (
    <HelpTip
      title={label}
      body={hint}
      danger={f.danger}
      dangerNote={
        f.danger
          ? en
            ? 'High-risk protected setting: enabling/relaxing requires confirmation (confirm=true).'
            : '高危受控项：向高风险方向修改时会触发二次确认 (confirm=true) 并写入审计日志。'
          : undefined
      }
      meta={
        <div className="setting-tip-meta-list">
          {metaParts.map((part, i) => (
            <span key={i} className="setting-tip-meta-chip">
              {part}
            </span>
          ))}
        </div>
      }
    />
  )
}

// ---------------------------------------------------------------- 分类 / 字段

export function CategoryCard(props: {
  cat: SettingsPanelCategory
  draft: Record<string, SettingValue>
  setDraft: Dispatch<SetStateAction<Record<string, SettingValue>>>
  onReset: () => void
  resetting: boolean
  extraActions?: ReactNode
}) {
  const { cat } = props
  const dirty = (cat.fields ?? []).filter((f) => f.path in props.draft).length
  // 后端给中英两套标签；英文模式下优先用 label_en。
  const en = getLang() === 'en'
  const title = (en ? cat.label_en : cat.label) || cat.key
  const subtitle = en ? (cat.desc_en ?? cat.desc) : cat.desc
  return (
    <Card
      className="settings-card"
      title={title}
      subtitle={subtitle}
      actions={
        <>
          {props.extraActions}
          {dirty > 0 && <Badge tone="warn">{t('set.pending', { n: dirty })}</Badge>}
          <Button size="sm" kind="ghost" busy={props.resetting} onClick={props.onReset}>
            {t('common.reset')}
          </Button>
        </>
      }
    >
      {/* 字段栅格: 每列固定下限, 长文本/列表跨整行, 数值输入定宽 120px */}
      <div className="form-grid">
        {(cat.fields ?? []).map((f) => {
          const wide = f.type === 'text' || kindOf(f) === 'list' || isWideText(f.value)
          return (
            <div key={f.path} className={wide ? 'full' : undefined}>
              <FieldEditor
                field={f}
                value={f.path in props.draft ? props.draft[f.path] : f.value}
                onChange={(v) => props.setDraft((p) => ({ ...p, [f.path]: v }))}
              />
            </div>
          )
        })}
      </div>
    </Card>
  )
}

// R2: PageSettings 弹层复用同一字段编辑器, 保持两处渲染/校验一致, 且每项均自带 `?` 悬浮提示。
export function FieldEditor(props: {
  field: SettingsPanelField
  value: SettingValue
  onChange: (v: SettingValue) => void
}) {
  const f = props.field
  const en = getLang() === 'en'
  const kind = kindOf(f)
  const hint = fieldTooltip(f.path)
  const range =
    f.min !== null && f.min !== undefined
      ? en
        ? `Range ${f.min} ~ ${f.max ?? '?'}`
        : `范围 ${f.min} ~ ${f.max ?? '?'}`
      : undefined

  // 仅底层 4 道核心安全边界 (allow_write / allow_order / full_trust / kill_switch) 锁定到上方 SecuritySwitches;
  // 其余受控项 (如 im.mode / comment_ai.require_approval) 可直接在此或工具页弹窗编辑，保存时由 Confirm 兜底 confirm=true。
  const isCoreBoundary = Boolean(riskOf(f.path))

  const control = isCoreBoundary ? (
    <div className="muted hint">{t('cat.dangerHere')}</div>
  ) : kind === 'bool' ? (
    <Toggle
      checked={props.value === true}
      danger={f.danger}
      onChange={props.onChange}
      label={
        props.value === true
          ? en
            ? 'Enabled'
            : '开启'
          : en
            ? 'Disabled'
            : '关闭'
      }
    />
  ) : kind === 'enum' ? (
    <Select
      value={toText(props.value)}
      onChange={props.onChange}
      options={(ENUM_OPTIONS[f.path] ?? [toText(props.value)]).map((v) => ({ value: v, label: v }))}
    />
  ) : kind === 'int' || kind === 'float' ? (
    // 数值输入定宽: 否则在 form-grid 里会被拉成整列宽, 一行只放得下一个字段。
    <div style={{ maxWidth: 132 }}>
      <Input
        type="number"
        value={toText(props.value)}
        onChange={(raw) => {
          // 空串不进草稿: 后端 BOUNDS 校验会把 "" 判为"需要数值"并逐条拒绝, 不如直接忽略。
          if (raw.trim() === '') return
          const n = Number(raw)
          if (!Number.isFinite(n)) return
          props.onChange(kind === 'int' ? Math.round(n) : n)
        }}
      />
    </div>
  ) : kind === 'list' ? (
    listControl(props.value, props.onChange)
  ) : (
    <Input value={toText(props.value)} onChange={props.onChange} />
  )

  return (
    <Field
      label={
        <span className="setting-label-row">
          <span>{fieldLabel(f.path, f.key)}</span>
          <SettingHelpTip field={f} hint={hint} />
        </span>
      }
      hint={range}
      danger={f.danger}
    >
      {control}
    </Field>
  )
}

function listControl(value: unknown, onChange: (v: unknown) => void) {
  if (!Array.isArray(value)) return <div className="muted hint">非列表: {toText(value)}</div>
  if (!isStringList(value)) {
    // 元素是对象 (如 alerts.rules) —— 文本化会丢结构, 只能只读。
    return (
      <div className="muted hint">
        该列表含非字符串元素 (共 {value.length} 项), 为避免改坏结构此处只读。
      </div>
    )
  }
  return (
    <Input
      value={value.join(', ')}
      onChange={(raw) =>
        onChange(
          raw
            .split(/[,，]/)
            .map((x) => x.trim())
            .filter(Boolean),
        )
      }
      placeholder={t('cat.csvHint')}
    />
  )
}

export function ResetDialog(props: {
  cat: string | null
  busy: boolean
  error: ApiError | null
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <>
      <Confirm
        open={!!props.cat}
        busy={props.busy}
        title={t('cat.resetTitle')}
        confirmLabel={t('cat.resetLabel')}
        onCancel={props.onCancel}
        onConfirm={props.onConfirm}
        body={
          <>
            <p>
              分类 <Mono>{props.cat}</Mono> 的所有字段会被重置为后端内置默认值, 本机已有改动会丢失。
            </p>
            <p className="muted hint">
              高危项按当前内置默认复位 (allow_order / full_trust = false;
              默认写库与真发保护复位为安全值), 这一步不需要 confirm。
            </p>
          </>
        }
      />
      {props.error && <ErrorBox error={props.error} onRetry={() => undefined} />}
    </>
  )
}
