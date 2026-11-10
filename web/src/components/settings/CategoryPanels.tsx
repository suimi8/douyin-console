// 分类面板 + 字段编辑器 + 恢复默认对话框。
// 字段类型判定容错: type 缺失或换名时按 value 的运行时类型兜底。

import type { Dispatch, SetStateAction } from 'react'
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
import type { SettingsPanelCategory, SettingsPanelField } from '../SecuritySwitches'
import { ENUM_OPTIONS, FIELD_HINTS, FIELD_HINTS_EN, fieldLabel, isStringList, kindOf, toText } from './shared'
import type { SettingValue } from './shared'

/** 值特别长的字符串字段跨整行, 避免输入框被压成一两个字宽。 */
function isWideText(v: unknown): boolean {
  return typeof v === 'string' && v.length > 24
}

// ---------------------------------------------------------------- 分类 / 字段

export function CategoryCard(props: {
  cat: SettingsPanelCategory
  draft: Record<string, SettingValue>
  setDraft: Dispatch<SetStateAction<Record<string, SettingValue>>>
  onReset: () => void
  resetting: boolean
}) {
  const { cat } = props
  const dirty = (cat.fields ?? []).filter((f) => f.path in props.draft).length
  // 后端给中英两套标签；英文模式下优先用 label_en。
  const en = getLang() === 'en'
  const title = (en ? cat.label_en : cat.label) || cat.key
  const subtitle = en ? (cat.desc_en ?? cat.desc) : cat.desc
  return (
    <Card
      title={title}
      subtitle={subtitle}
      actions={
        <>
          {dirty > 0 && <Badge tone="warn">{dirty} 项待保存</Badge>}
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

// R2: PageSettings 弹层复用同一字段编辑器, 保持两处渲染/校验一致。
export function FieldEditor(props: {
  field: SettingsPanelField
  value: SettingValue
  onChange: (v: SettingValue) => void
}) {
  const f = props.field
  const kind = kindOf(f)
  const hint = getLang() === 'en'
    ? (FIELD_HINTS_EN[f.path] ?? FIELD_HINTS[f.path])
    : FIELD_HINTS[f.path]
  const range =
    f.min !== null && f.min !== undefined ? `范围 ${f.min} ~ ${f.max ?? '?'}` : undefined

  const control = f.danger ? (
    // 高危字段不在这里改: 统一走上方的 SecuritySwitches (带 confirm 流程), 避免两条提交路径。
    <div className="muted hint">
      {t('cat.dangerHere')}
    </div>
  ) : kind === 'bool' ? (
    <Toggle checked={props.value === true} onChange={props.onChange} label={String(props.value === true)} />
  ) : kind === 'enum' ? (
    <Select
      value={toText(props.value)}
      onChange={props.onChange}
      options={(ENUM_OPTIONS[f.path] ?? [toText(props.value)]).map((v) => ({ value: v, label: v }))}
    />
  ) : kind === 'int' || kind === 'float' ? (
    // 数值输入定宽: 否则在 form-grid 里会被拉成整列宽, 一行只放得下一个字段。
    <div style={{ maxWidth: 120 }}>
      <Input
        type="number"
        value={toText(props.value)}
        onChange={(t) => {
          // 空串不进草稿: 后端 BOUNDS 校验会把 "" 判为"需要数值"并逐条拒绝, 不如直接忽略。
          if (t.trim() === '') return
          const n = Number(t)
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
        <span>
          {fieldLabel(f.path, f.key)}
          {hint ? <span className="muted"> · {hint}</span> : null}
        </span>
      }
      hint={range}
      danger={f.danger}
    >
      {control}
      <div className="muted hint" style={{ fontSize: 11.5 }}>
        <Mono>{f.path}</Mono> · type={f.type ?? '?'}
      </div>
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
      onChange={(t) =>
        onChange(
          t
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
              F2 后 allow_write 与 im 真发类默认 true/false, 见设置中心),
              这一步不需要 confirm。
            </p>
          </>
        }
      />
      {props.error && <ErrorBox error={props.error} onRetry={() => undefined} />}
    </>
  )
}
