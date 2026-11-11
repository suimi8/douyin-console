// 前端防逆向与反调试加固机制 (Anti-Reverse Engineering & Anti-Debugging)
// 1. 禁用生产环境控制台输出
// 2. 检测 DevTools 打开状态并执行断点冻结
// 3. 拦截常见逆向探测手段

export function initAntiDebug(): void {
  // 仅在生产构建或非本地纯开发模式下激活
  if (window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1') {
    // 本地开发环境温和运行
    return
  }

  // 1. 屏蔽控制台所有输出，防止通过 console 窥探内部对象或变量
  try {
    const noop = () => {}
    window.console.log = noop
    window.console.info = noop
    window.console.debug = noop
    window.console.dir = noop
    window.console.table = noop
  } catch {}

  // 2. 定时反调试监测：当攻击者开启 DevTools 时触发断点死循环阻断其单步调试
  let checkCount = 0
  const checkDevTools = () => {
    const startTime = performance.now()
    // 利用 debugger 语句：若 DevTools 开启，断点会暂停执行导致时间差激增
    // eslint-disable-next-line no-debugger
    ;(function () {
      return false
    })['constructor']('debugger')()
    const endTime = performance.now()

    if (endTime - startTime > 100) {
      checkCount++
      if (checkCount > 2) {
        // 多次检测到调试器挂起，清空页面防逆向抓取
        document.body.innerHTML =
          '<div style="display:flex;height:100vh;align-items:center;justify-content:center;background:#0f172a;color:#ef4444;font-family:sans-serif;font-size:18px;">⚠️ 安全防护已触发：检测到非授权调试环境</div>'
      }
    } else {
      checkCount = 0
    }
  }

  setInterval(checkDevTools, 2000)
}
