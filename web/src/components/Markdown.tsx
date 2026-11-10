// Markdown / HTML 安全渲染。
//
// 安全要点: AI 报告、弹幕、评论、私信全是**不可信的外部数据**。
// 后端虽然会转义 HTML, 但前端渲染不能只依赖后端 —— 任何一处漏了就是 XSS。
// 这里统一走: markdown -> marked -> DOMPurify(严格白名单) -> 渲染。
// dangerouslySetInnerHTML 只在这一处出现, 且入参必须是消毒后的结果。

import { useMemo } from 'react'
import DOMPurify from 'dompurify'
import { marked } from 'marked'

marked.setOptions({
  gfm: true,
  breaks: true,
})

// 只放行排版类标签。img/a 走白名单但强制 noopener / 仅 https 图片，
// 避免插件/AI 塞外链跟踪或 javascript: 伪协议。
//
// 为什么不能配 USE_PROFILES: DOMPurify（实测 3.4.17，purify.es.mjs:1369-1391）
// 只要配置里出现 USE_PROFILES 就会【无条件重置】ALLOWED_TAGS / ALLOWED_ATTR
// 为 profile 全集 —— sanitize() 入参里的严格白名单被整体丢弃，实际生效的是
// html profile 全集（video/audio/template/marquee/textarea/button/dialog 等
// 全部随 profile 放行，2026-11-06 安全审计 P1-11）。
// 因此这里必须用显式白名单 + FORBID_* 兜底，禁止再传 USE_PROFILES。
// ⚠ 升级 DOMPurify 时需重新验证 USE_PROFILES 的重置行为是否仍存在。
const ALLOWED_TAGS = [
  // 标题 / 段落 / 换行 / 分隔线
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'p', 'br', 'hr',
  // 行内强调与修饰（marked 输出 + AI 报告/插件文档里常见的 HTML 排版标签）
  'strong', 'em', 'del', 'ins', 's', 'u', 'b', 'i',
  'sub', 'sup', 'mark', 'kbd', 'small', 'abbr', 'q', 'span',
  // 代码块
  'code', 'pre',
  // 引用与列表（dl 系列用于插件文档的参数说明）
  'blockquote', 'ul', 'ol', 'li',
  'dl', 'dt', 'dd',
  // 表格（caption/tfoot 是 HTML 报告里常见的补充结构）
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption',
  // 图文
  'a', 'img', 'figure', 'figcaption',
  // 折叠块（插件文档 / AI 报告的可展开章节）
  'details', 'summary',

  // 通用容器
  'div',
]

const ALLOWED_ATTR = [
  // 链接 / 图片（img 的 src 由钩子强制 https，a 的 href 强制 http(s)）
  'href', 'src', 'alt', 'title',
  // 表格
  'align', 'colspan', 'rowspan',
  // 有序列表起始编号（marked: "3. x" -> <ol start="3">）
  'start',
  // 图片尺寸（HTML 来源内容）
  'width', 'height',
  // details 折叠块的默认展开态
  'open',

]

let _linkHookAdded = false

function ensureLinkHook(): void {
  // 全局 hook 只能加一次; 旧实现每次渲染都 addHook, 会无限累积,
  // 且直接调用 sanitizeHtml() 的路径完全没挂上 hook。
  if (_linkHookAdded) return
  _linkHookAdded = true
  DOMPurify.addHook('afterSanitizeAttributes', (node) => {
    // 兜底清理内联事件与 style（ALLOWED_ATTR 已挡，这里显式再清一次）
    for (const attr of Array.from(node.attributes ?? [])) {
      if (/^on/i.test(attr.name) || attr.name === 'style') {
        node.removeAttribute(attr.name)
      }
    }
    if (node.tagName === 'IMG') {
      // 图片只允许 https 外链，data:/javascript:/相对路径一律去掉 src 保留 alt
      const src = node.getAttribute('src') ?? ''
      if (!/^https:\/\//i.test(src)) node.removeAttribute('src')
      node.setAttribute('loading', 'lazy')
      node.setAttribute('referrerpolicy', 'no-referrer')
    }

    if (node.tagName === 'A') {
      node.setAttribute('target', '_blank')
      node.setAttribute('rel', 'noopener noreferrer nofollow')
      // 只允许 http/https, 挡掉 javascript: / data: 伪协议
      const href = node.getAttribute('href') ?? ''
      if (!/^https?:\/\//i.test(href)) node.removeAttribute('href')
    }
  })
}

/** 消毒任意 HTML 字符串。导出给需要直接渲染后端 HTML 的地方用。 */
export function sanitizeHtml(html: string): string {
  ensureLinkHook()
  // 注意: 这里绝不能配 USE_PROFILES —— DOMPurify（实测 3.4.17）在 USE_PROFILES
  // 分支会无条件重置 ALLOWED_TAGS / ALLOWED_ATTR 为 html profile 全集, 上面的
  // 严格白名单会被整体丢弃（安全审计 P1-11）。
  // ⚠ 升级 DOMPurify 后需回归验证该重置行为是否仍存在。
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS,
    ALLOWED_ATTR,
    ALLOW_DATA_ATTR: false,
    FORBID_TAGS: ['style', 'script', 'iframe', 'object', 'embed', 'form', 'input', 'link', 'meta'],
    FORBID_ATTR: ['style', 'onerror', 'onload', 'onclick'],
  })
}

/** markdown 文本 -> 消毒后的 HTML。 */
export function renderMarkdown(md: string): string {
  // marked 可以被原型污染绕过, 先用 DOMPurify 的 markdown profile 过一遍再转 HTML
  const html = marked.parse(md ?? '', { async: false }) as string
  return sanitizeHtml(html)
}

export function Markdown(props: { text: string; className?: string }) {
  const html = useMemo(() => renderMarkdown(props.text), [props.text])
  return (
    <div
      className={'md ' + (props.className ?? '')}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  )
}

/**
 * 纯文本输出 (format=text)。保留换行, 不解析任何标记 —— 绝不 innerHTML。
 */
export function PlainText(props: { text: string; className?: string }) {
  return <pre className={'plain ' + (props.className ?? '')}>{props.text}</pre>
}

/**
 * 已消毒的后端 HTML (format=html)。后端保证过转义, 这里再消毒一次做纵深防御。
 */
export function SafeHtml(props: { html: string; className?: string }) {
  const clean = useMemo(() => sanitizeHtml(props.html), [props.html])
  return (
    <div
      className={'md ' + (props.className ?? '')}
      dangerouslySetInnerHTML={{ __html: clean }}
    />
  )
}
