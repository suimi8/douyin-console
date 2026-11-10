# Telegram与企业微信开播告警推送机器人 (`live.webhook.bot`)

实时监听抖音直播间开播状态、大额打赏突增与系统规则告警，将通知自动格式化为企业微信 Markdown、飞书交互卡片或 Telegram 富文本消息，并进行异步 HTTP 投递。

---

## 🌟 核心特性

1. **多通道一键切换**：支持企业微信（WeCom）、飞书（Feishu/Lark）、Telegram Bot 三大主流协同办公平台。
2. **事件驱动实时触发**：
   - 订阅 `alert.fired`：即时捕获敏感词舆情、在线骤降、网络异常等系统监控告警。
   - 订阅 `room.sample`：通过开播状态机，自动检测主播上线开播及全场互动突增。
3. **多重安全防护**：内置严格的 SSRF 校验（集成 `netguard`），防止私网/内网探测；提供 60~300 秒自适应防刷屏冷却锁。
4. **可视化表单与实时日志**：集成 Schema 驱动的配置表单（实时保存生效）与推送审计日志流组件。

---

## 📋 清单与权限声明 (`manifest.json`)

```json
{
  "plugin_id": "live.webhook.bot",
  "name": "Telegram与企业微信开播告警推送机器人",
  "version": "1.0.0",
  "permissions": [
    "events:subscribe",
    "net:http",
    "settings:read",
    "ui:panel"
  ],
  "event_subscriptions": [
    "alert.fired",
    "room.sample"
  ],
  "config": {
    "webhook_type": "wechat",
    "webhook_url": "",
    "tg_chat_id": "",
    "notify_on_live": true,
    "notify_on_large_gift": true
  }
}
```

---

## 🚀 机器人创建与配置教程

### 1. 企业微信机器人 (WeCom)
1. 在企业微信群聊中点击右上角设置 ➔ **添加群机器人** ➔ **新创建一个机器人**。
2. 复制生成的 Webhook 地址，格式通常为：
   ```text
   https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   ```
3. 在插件控制面板表单中：
   - `推送通道平台`: 选择 `wechat`
   - `Webhook 地址`: 粘贴上述完整链接

### 2. 飞书自定义机器人 (Feishu/Lark)
1. 在飞书群组设置中点击 **群机器人** ➔ **添加机器人** ➔ 选择 **自定义机器人**。
2. 设置机器人名称并完成创建，复制 Webhook 地址：
   ```text
   https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   ```
3. 在插件控制面板表单中：
   - `推送通道平台`: 选择 `feishu`
   - `Webhook 地址`: 粘贴飞书 Webhook 地址

### 3. Telegram Bot
1. 在 Telegram 中搜索官方账号 `@BotFather`，发送 `/newbot` 并按提示完成创建。
2. 获取你的 **Bot API Token**（形如 `123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ`）。
3. 将你的 Bot 拉入指定群聊或私聊发送 `/start`。通过 `@userinfobot` 或访问 `https://api.telegram.org/bot<TOKEN>/getUpdates` 获取对应的 `chat_id`。
4. 在插件控制面板表单中：
   - `推送通道平台`: 选择 `telegram`
   - `Webhook 地址 / TG Token`: 填入 Bot Token 或完整 API 链接
   - `Telegram Chat ID`: 填入你的 `chat_id`（如 `-100123456789`）

---

## ⚙️ 触发规则与过滤项

- **开播/停播实时提醒 (`notify_on_live`)**：
  当采集进程首次采集到目标直播间且在线观众 > 0 时，判定为新开播并下发欢迎通知。
- **大额打赏/互动爆发提醒 (`notify_on_large_gift`)**：
  当弹幕流速率突破 120 条/分钟或捕获到大额礼物总值突增时，自动标记为放量节点并推送。
- **指标异常告警 (`alert.fired`)**：
  若系统规则命中（如掉线、断流、差评激增），以高优先级红色/黄色警报图标立即触达运维人员。

---

## 🖥 UI 面板数据源接口

- `kpi_pushed_count`: 累计推送通知总数（卡片）。
- `kpi_bot_status`: 机器人通道连通性与配置就绪状态（卡片）。
- `webhook_config_form`: 动态修改通道、Token、开关项并一键保存（表单）。
- `bot_event_logs`: 实时查看最新 200 条推送事件、冷却抑制记录与响应码（日志）。
