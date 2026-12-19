// 保留导出签名以兼容入口调用；不再使用 Function('debugger') 或清空 DOM，
// 避免触发 CSP 违规或在主线程抖动/正常使用开发者工具时销毁用户编辑中的工作态。

export function initAntiDebug(): void {
  // Intentional CSP-compliant no-op.
}
