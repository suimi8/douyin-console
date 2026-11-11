// IM 发送链路的能力总览。数据来自 console/IM_FINDINGS.md 附录 A~K,
// 集中放在这里, 便于与研究结论同步。
export type Status = 'done' | 'partial' | 'todo' | 'blocked'

export interface CapItem {
  name: string
  status: Status
  detail: string
}

export interface Channel {
  host: string
  kind: string
  dir: 'send' | 'recv' | 'both'
  note: string
}

export const CHANNELS: Channel[] = [
  {
    host: 'imapi.douyin.com',
    kind: 'HTTP POST /v1/message/send',
    dir: 'send',
    note: '发消息走这里, 不走 WS。实测 query 可为空、a_bogus/msToken 均非必需 (仅 cookie + protobuf 即可)',
  },
  {
    host: 'frontier-im.douyin.com',
    kind: 'WSS /ws/v2 (fpid=9)',
    dir: 'recv',
    note: '收 IM 推送, service=5。只发文本 "hi" 心跳, 不发二进制帧',
  },
  {
    host: 'frontier-pc.douyin.com',
    kind: 'WSS /ws/v2 (fpid=32)',
    dir: 'recv',
    note: '同样收推送。access_key = md5(盐 + user_unique_id + 盐), 已实跑校验',
  },
  {
    host: 'bytelink100-ws.douyin.com',
    kind: 'WSS /bytelink/wss/v1',
    dir: 'both',
    note: '直播互动, 有完整 subscribe / subscribe_ack 二进制帧',
  },
]

export const CAPS: CapItem[] = [
  {
    name: 'WS 握手 (HTTP 101)',
    status: 'done',
    detail:
      'host / fpid / device_id / 子协议 pbbp2 / 请求头全部实测确认。纯 Python 无浏览器重放成功 (_work/fws_replay.py)',
  },
  {
    name: 'access_key 算法',
    status: 'done',
    detail: 'access_key = md5(fpID + 盐 + deviceID + 盐)。SDK 实算与 Node md5 4/4 完全一致',
  },
  {
    name: 'FWS/Blink 帧信封',
    status: 'done',
    detail:
      'protobuf 信封完全解出: f1 SeqID / f2 LogID / f3 service / f4 method / f5 headers[] / f6 "pb" / f7 命令 / f8 body',
  },
  {
    name: '发信端点与参数',
    status: 'done',
    detail: 'POST /v1/message/send 的 query 四参数与请求头全已知, 响应 f4="OK" 即成功',
  },
  {
    name: '发送方向分工',
    status: 'done',
    detail: '发送走 HTTP, WS 只收推送。抓 118 帧全 RECV 零 SENT, 已确认',
  },
  {
    name: 'bd-ticket-guard 头',
    status: 'done',
    detail: 'protocol/secsdk_signer.js 能在 Node 生成 bd-ticket-guard-* 全套',
  },
  {
    name: 'dTrait 指纹',
    status: 'done',
    detail: 'protocol/dtrait_probe.js 真实加载核心 SDK, 产出 34 个 str_N 指纹字段',
  },
  {
    name: 'a_bogus 签名器定位',
    status: 'done',
    detail:
      'byted_acrawler.frontierSign, 来自 c-webmssdk/1.0.0.20。算法是 HNOJ 魔数的自定义 VM 字节码',
  },
  {
    name: '签名器 Node 运行',
    status: 'done',
    detail: 'webmssdk VM 已在纯 Node 跑通, frontierSign 能吐出真实 X-Bogus (16 字符)',
  },
  {
    name: '完整 a_bogus (192 字符)',
    status: 'done',
    detail:
      '已定位并跑通: bdms_1.0.1.19_fix.js 的 VM 字节码在 XHR send 时追加 a_bogus。纯 Node 离线产出 188/192 字符, 单次 ~2ms (protocol/abogus_bdms.js + abogus_bridge.py, 见 docs/A_BOGUS_BDMS.md)',
  },
  {
    name: 'msToken 来源',
    status: 'done',
    detail:
      '契约 URL /web/common?ms_appid=6383 + 抓包体实测稳定铸 184; 轮换出的 token 可作下代种子自续 (120+ 代验证)。mstoken.py 常驻守护剩余<8h 自动换新, 失败退避 30min→2h, 全程审计 mstoken.auto_refresh',
  },
  {
    name: '发信 protobuf 信封',
    status: 'done',
    detail:
      'console/im_proto.py 已字节级复刻 2202 字节信封: 34 个顶层字段 + f8.f100 消息体, 真实样本 decode→encode 回环完全一致',
  },
  {
    name: '消息正文加密',
    status: 'done',
    detail:
      '实测不需要加密: f100.f4 content 是明文 JSON (aweType=700), f100.f7 的 121 字符是服务端下发的 ticket, 原样回传即可',
  },
  {
    name: 'WS 收信客户端',
    status: 'done',
    detail:
      'console/im_ws.py 收信闭环: push 为事件驱动 (自发自收实测 ≤5s 收 push 并入 im_messages), 无需 subscribe 帧 (77B 探针被 frontier 静默忽略), "hi" 心跳 + 指数退避重连完备; frontier host 不需要 x-secsdk-web-signature',
  },
  {
    name: '日限额持久化',
    status: 'done',
    detail:
      'console/im_limits.py 落库计数, 已接进 SendGate 真实发送路径。被拒不消耗配额, 跨重启有效',
  },
  {
    name: 'messages_by_user peer 过滤',
    status: 'done',
    detail:
      '该接口服务端不过滤, 已按 conversation_id 分段 / sender_uid / sec_sender 三重兜底在客户端过滤',
  },
  {
    name: '抓包流程产品化',
    status: 'done',
    detail: 'console/capture_cli.py: start / stop / status / parse 四个子命令, cookie 从账号库读取',
  },
  {
    name: '端到端程序化发送',
    status: 'done',
    detail: '2026-10-18 实测 3/3 通过: query 为空 + cookie + protobuf 信封即可, ticket 自动获取, 服务端回读一致',
  },
]

export const SEND_QUERY: { key: string; sample: string; note: string }[] = [
  { key: 'msToken', sample: '(184 字符)', note: '会话 token, 响应头 x-ms-token 会下发新的' },
  { key: 'a_bogus', sample: '(188/192 字符)', note: '请求签名 —— 已由 bdms 1.0.1.19 复刻; 发信实测不需要' },
  { key: 'verifyFp', sample: 'verify_mtiyua61_…', note: '即 cookie 里的 s_v_web_id' },
  { key: 'fp', sample: 'verify_mtiyua61_…', note: '与 verifyFp 同值' },
]

export const SEND_HEADERS = [
  'x-tt-session-dtrait',
  'bd-ticket-guard-client-data',
  'bd-ticket-guard-ree-public-key',
  'bd-ticket-guard-web-sign-type: 1',
  'bd-ticket-guard-web-version: 2',
  'bd-ticket-guard-version: 2',
  'Content-Type: application/x-protobuf',
]

export interface Task {
  id: string
  title: string
  status: Status
  priority: number
  approach: string
  files: string
}

export const TASKS: Task[] = [
{
    id: 'K-2',
    title: '现场抓栈定位 a_bogus 签名器',
    status: 'done',
    priority: 2,
    approach:
      '已完成: signer_trace 抓到 114 次 a_bogus, 栈顶固定 bdms_1.0.1.19_fix.js:2:131912 → 131083 → 130952; 已用原版 SDK 在 Node 复刻 (protocol/abogus_bdms.js)。',
    files: 'protocol/abogus_bdms.js, protocol/abogus_bridge.py, docs/A_BOGUS_BDMS.md',
  },
  {
    id: 'K-3',
    title: 'msToken 自动化获取',
    status: 'done',
    priority: 3,
    approach:
      '已完成: 契约 URL /web/common?ms_appid=6383 + 抓包体稳定铸 184, 轮换 token 可作下代种子自续; mstoken.py 常驻守护剩余<8h 自动换新, 审计 mstoken.auto_refresh。',
    files: 'console/mstoken.py, console/run.py, _work/agent_notes/MS_TOKEN_ALGO.md',
  },
  {
    id: 'B-1',
    title: '发信 protobuf 信封复刻',
    status: 'done',
    priority: 4,
    approach:
      '已完成。console/im_proto.py 手写 wire 编解码, 2202 字节真实样本回环一致; 字段表与嵌套层次见模块 docstring。',
    files: 'console/im_proto.py, _work/im_proto_selftest.py',
  },
  {
    id: 'B-1b',
    title: '消息正文加密（已撤销）',
    status: 'done',
    priority: 0,
    approach:
      '结论撤销: 正文是明文 JSON (aweType=700), f100.f7 的 121 字符是服务端 ticket。不存在正文加密层, 无需再攻。',
    files: 'console/im_proto.py',
  },
  {
    id: 'B-2',
    title: '端到端发送 + 闸门接线',
    status: 'done',
    priority: 5,
    approach:
      '已完成: 2026-10-18 实测 3/3, query 为空即可发信; SendGate 四道闸门 + 限额 + ticket 自动获取均已接入, 默认仍 dry_run=true。',
    files: 'console/im_send.py, console/im_proto.py, web/src/components/SendGatePanel.tsx',
  },
  {
    id: 'B-3',
    title: 'IM 日限额持久化',
    status: 'done',
    priority: 6,
    approach:
      '已完成。im_limits.check_and_consume 落库计数并接进 SendGate.check, 被拒不消耗配额。14 项自检通过。',
    files: 'console/im_limits.py, console/im_store.py, console/im_send.py',
  },
  {
    id: 'B-4',
    title: 'WS 收信接入 IM 会话同步',
    status: 'partial',
    priority: 7,
    approach:
      'im_ws.py 已能握手/解析/落库并自检通过。剩余: 客户端 subscribe 触发条件与首帧未定, 默认关闭以免与浏览器会话互踢。',
    files: 'console/im_ws.py, console/im_ws_store.py',
  },
  {
    id: 'B-5',
    title: '抓包流程产品化',
    status: 'done',
    priority: 8,
    approach:
      '已完成。console/capture_cli.py 提供 start/stop/status/parse; cookie 从账号库读, 全程只读观测。',
    files: 'console/capture_cli.py',
  },
  {
    id: 'B-6',
    title: '修正 messages_by_user 的 peer 过滤',
    status: 'done',
    priority: 9,
    approach:
      '已完成。服务端不过滤, 客户端按 conversation_id 分段 + sender_uid + sec_sender 过滤, peer_filter=False 可取全量对照。13 项自检通过。',
    files: 'console/im.py, _work/b6_filter_selftest.py',
  },
]

export const PITFALLS: { wrong: string; right: string }[] = [
  {
    wrong: '发送走 WebSocket',
    right: '发送走 HTTP POST imapi/v1/message/send。抓 118 帧全 RECV, 零 SENT',
  },
  {
    wrong: 'WS 握手需要 native 签名凭据',
    right: '只要 access_key = md5(盐+deviceID+盐), 无 native 依赖。握手头全是标准浏览器头',
  },
  {
    wrong: 'bd-ticket 头与 IM access 无关',
    right: '之前是无效实验 —— 只发了裸 protobuf。真实请求里 a_bogus/msToken/verifyFp/dtrait 与 bd-ticket-guard 同时存在',
  },
  {
    wrong: '只有 frontier-im 一个 host',
    right: 'frontier-pc 与 frontier-im 并存, 只是 fpid/device_id/盐不同',
  },
  {
    wrong: 'device_id 是 19 位 user_unique_id',
    right: '两条通道不同: fpid=32 用 19 位 webId, fpid=9 用 11 位 uid',
  },
  {
    wrong: 'a_bogus 需要自己实现',
    right: '是 webmssdk 自定义 VM 字节码, 但已能在纯 Node 跑通, 不必写解释器',
  },
  {
    wrong: '发信 body 内嵌 gzip 块, 正文是明文',
    right:
      '实测无 gzip。f8.f100.f7 是 121 字符纯 base64 密文 —— 正文被加密, 与 a_bogus 同属 webmssdk 密码学层',
  },
  {
    wrong: 'a_bogus 由 webmssdk 的 kHttp 路径产出, 继续啃混淆代码就能拿到',
    right:
      '定性: webmssdk 只有 _0x2356e9/_0xbdb873 两个包装器, 参数名都写死成 X-Bogus, 该 SDK 产不出 a_bogus。改用 CDP 现场抓栈定位真正的签名器 chunk',
  },
  {
    wrong: '加载 webmssdk 前要置 module/exports=undefined 才能避免报错',
    right:
      '方向反了。那样虽不报错, 但 UMD 会走 factory(globalThis.byted_acrawler={}), 照样拿不到 API。正确做法: 补齐 module/exports/require, 再把 module.exports 回填给 window.byted_acrawler',
  },
  {
    wrong: 'aweType=501 直接出现在 body 里',
    right:
      '逐字节解析没见到 501。消息体是 f1 conv_id / f2=2 / f3 conv_id / f4 对方资料 JSON / f5×3 kv / f6=5 / f7 密文 / f8 client_message_id',
  },
]