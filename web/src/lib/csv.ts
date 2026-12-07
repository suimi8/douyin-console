/**
 * 客户端 CSV 单元格安全转义（MED-07: CSV / DDE 公式注入中和）。
 *
 * 若单元格原文或去除左侧空白后的文本以 `=`、`+`、`-`、`@`、`\t` 或 `\r` 开头，
 * 自动前置单引号 `'` 防止 Excel / LibreOffice / WPS 将其解析为公式或 DDE 命令；
 * 随后按 RFC 4180 将 `"` 双写为 `""` 并以双引号包裹。
 */

const FORMULA_TRIGGER_RE = /^[=+\-@\t\r]/

export function csvEscapeCell(v: unknown): string {
  const raw = v === null || v === undefined ? '' : String(v)
  const neutralized =
    FORMULA_TRIGGER_RE.test(raw) || FORMULA_TRIGGER_RE.test(raw.trimStart())
      ? `'${raw}`
      : raw
  return `"${neutralized.replace(/"/g, '""')}"`
}
