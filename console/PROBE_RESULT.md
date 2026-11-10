# webcast 端点实测记录 (room_id = 142643042688 / 真实开播房间)

日期: 2026-10-16
账号: 本地登录态 (sessionid + UIFID 320B + webid + verifyFp), `material_report().usable = True`
签名栈: `a_bogus` / `X-Bogus` / `X-MS-STUB` (webmssdk VMP 本地复刻)
节流: 2 s/请求, 只读, 无写操作

---

## 0. 关键突破: 参数模板才是真凶 (不是签名)

第一轮用 v5 的 aweme 公共参数打 webcast, 全部失败。比对仓库里客户端**实际抓到的完整 URL**
(`out/cacheurls/all_urls.txt`) 后发现 webcast 需要一套**不同**的公共参数:

| 参数 | v5 发的 (aweme) | 客户端真实 (webcast) |
|------|-----------------|----------------------|
| `device_platform` | `web_pc` | **`webapp`** / `web` |
| `pc_client_type` | `1` | **`2`** |
| `app_name` | — | **`douyin_web`** |
| `webcast_sdk_version` | — | **`2450`** |
| `pc_libra_divert` / `platform` | — | **`Windows`** / **`PC`** |
| `downlink` / `effective_type` / `round_trip_time` | — | **网络参数必填** |
| `region` / `device_type` / `ignoreToast` | — | **`cn`** / `windows_device` / `true` |
| `info_by_scene` 参数 | 只有 `room_id` | **`live_id=1`** + `scene=aweme_video_feed_pc` |
| `feed/follow` host | live.douyin.com | **`www.douyin.com`** |
| `check_user_live_status` 参数 | — | **`user_ids`** (不是 `sec_user_id`) + `distribution_scenes=2` |

换成真实模板后, 原本"全部被封"的端点立刻返回真实数据。

---

## 1. 实测结果

| 端点 | host | 结果 |
|------|------|------|
| `/webcast/web/feed/follow/` | **www.douyin.com** | ✅ **1,209,704 B**, 20-21 个开播房间 |
| `/webcast/room/info_by_scene/` | live.douyin.com | ✅ **61,477 - 71,131 B**, 161 个顶层字段, `status=2`(直播中) |
| `/webcast/distribution/check_user_live_status/` | live.douyin.com | ✅ sc=0, 返回 `user_live` 明细 |
| `/webcast/setting/` | live.douyin.com | ✅ sc=0, **584 KB**, 872 个配置键 |
| `/webcast/dress/list/` | live.douyin.com | ✅ sc=0, **1,419,305 B** |
| `/webcast/room/web/enter/` | live.douyin.com | ❌ HTTP 200 + **0 字节** |
| `/webcast/room/web/comment/list/` | live.douyin.com | ❌ **404**(该 host 无此路由) |

### info_by_scene 单接口即覆盖 (161 字段)

```
id / id_str / status(2=直播中) / title / user_count(实测 20415~24764)
owner            主播档案 (nickname / avatar / sec_uid)
stream_url       拉流地址与分辨率档位 (default_resolution=HD1)
ecom_data.room_cart_v2.show_cart   小黄车标志 (实测 1 / 2)
has_commerce_goods / sell_goods    带货标志
like_count / web_count / stats     统计(实测为 0, 需另找端点)
top_fans / luckymoney_num / filter_words  实测为空, 需另找端点
challenge_info / room_tabs / room_view_stats / danmaku_detail / AnchorABMap ...
```

---

## 2. 已排除的原因

| 假设 | 验证 | 结果 |
|------|------|------|
| 签名不适用于 webcast | 换真实参数模板 | **假** —— 5 个端点 sc=0 返回真实数据 |
| GET vs POST | enter 分别 GET/POST | 均 200/0B, 不是方法问题 |
| 缺 `x-secsdk-web-signature` | 手动叠加 32 字符签名 | 仍 0B, 不是 secsdk 缺失 |
| host 选错 | 三 host 对比 | amemv 回 `url doesn't match`, live.douyin.com 才是对的 |
| 房间号格式 | `/webcast/room/web/room_id/<RID>/` | 404, 路由不存在 |
| 房间未开播 | 换 3 个真实开播房间 | info_by_scene 正常, 但 enter 仍 0B |

> `WRITE_OPS` 含 `/follow` 会误伤只读的 `webcast/web/feed/follow/`,
> 已在 `console/live.py::_allow_readonly_webcast()` 运行时放行 (不改 v5 源码)。

---

## 3. 剩余阻塞

### 3.1 `room/web/enter/` 返回 0 字节 (影响面最大)

`comment/list` `user_list` `gift/list` `product/list` `lottery` `share` `web_socket`
全在 `room/web/` 路由族下, 推测与 enter 同因。已排除方法/secsdk/host/房间号。
剩余候选: `msToken` 时效性、live 域专属 cookie、路径已迁移。

### 3.2 已通但数据为空的字段

`like_count` / `web_count` / `top_fans` / `luckymoney_num` / `filter_words`
在 `info_by_scene` 中实测全 0 —— 说明这些明细由其它端点提供
(很可能就在 `room/web/enter/` 的响应里, 或走 WebSocket 实时流)。

---

## 4. 能力表现状 (32 项)

| 状态 | 数量 | 内容 |
|------|------|------|
| **ready** | **28** | 视频 6 + 图文 2 + **直播间 8/8** + 实时互动 9 + 分析 2 + IM 在线 1 |
| probe | 2 | 分享列表 / 小黄车明细 |
| blocked | 2 | 小黄车商品详情 / 私信发送 |

---

## 5. 实时弹幕: WebSocket 不需要, HTTP 长轮询就够

### 5.1 端点来源

抓包语料 `out/cacheurls/all_urls.txt` 里存在**客户端真实调用**:

```
https://live.douyin.com/webcast/im/fetch/preview/
  endpoint=live_pc  identity=audience  fetch_rule=1
  need_persist_msg_count=15  resp_content_type=protobuf
  version_code=180800  browser_online=true  tz_name=Asia/Shanghai
```

响应 `Content-Type: application/protobuffer`, 实测 393 - 3221 B/轮。

### 5.2 WS 直连失败 (但不需要)

服务端在响应里下发了 WS 地址:

```
wss://webcast100-ws-web-lf.douyin.com/webcast/im/push/preview/
internal_src:dim|wss_push_room_id:...|wss_push_did:...|first_req_ms:...
             |fetch_time:...|seq:1|wss_info:0-...-0-0|wrds_v:76972725405692754590
```

直连该地址(含 / 不含签名、换 webcast3/5/100、带 internal_src 回传、共 9 种组合)
**一律返回 HTTP 200 而非 101** —— 服务端静默拒绝。
但 `fetch_rule` + `last_rtt` + `seq` + `internal_src` 说明它是**增量长轮询**协议:
把响应里的 `internal_src` 原样回传, 即可持续取到新消息。

### 5.3 长轮询实测

冷门房 (`7697264865148144424`):

```
poll0 len= 2779  193ms  msgs=['WebcastRoomDataSyncMessage','WebcastRoomStatsMessage','WebcastChatMessage']
poll1 len=  393  134ms  msgs=[]                      <- 空轮次(心跳)
poll2 len= 2429  142ms  msgs=['WebcastChatMessage']
poll3 len=  393  140ms  msgs=[]
poll4 len= 1751  158ms  msgs=['WebcastChatMessage']
```

顶流房 (`7697272934636800804`, 27 万人在线):

```
30 轮 / 75 秒 -> 511,322 B / 312 条弹幕   (约 4.2 条/秒)
11 轮 / 30 秒 -> 183,480 B / 114 条弹幕
```

### 5.4 礼物不是独立消息

`im/fetch/preview/` **只推 ChatMessage + RoomStats/RoomDataSync**。
30 轮 511 KB 扫描无任何 `WebcastGiftMessage` / `LikeMessage`。路径变体全试:

| 变体 | 结果 |
|------|------|
| `im/fetch/preview/` (baseline) | 23 KB, ChatMessage x14 |
| `im/fetch/full/` | **HTTP 400** (路由存在, 参数不对) |
| `im/fetch/` | 0 B |
| `im/push/preview/` | 404 |
| `im/push/full/` | 404 |
| `fetch_rule=2` / `=3` / `need_persist_msg_count=50` | 均只有 ChatMessage |

**礼物/表情以 `[名称]` 形式混在弹幕正文里**, 实测分布:

```
比心 x18   互粉 x3   色 x3   微笑 x3   666 x1   抠鼻 x1   赞 x1   爱心 x1
```

付费礼物(含音币)与贡献榜不在此通道。

### 5.5 RoomStatsMessage = 在线人数来源

```
f2.2 = '10万+'        分档显示串
f2.4 = '10万+在线观众'
f2.5 = 359840         实时在线观众数   <- 在线人数来源 (仅首轮下发)
f2.6 = 1663849727     未标注统计量 (疑似音币/累计值, 语义未确认)
f2.9 = 359840         与 f2.5 相同
```

### 5.6 采集窗输出

`GET /api/live/chat?room_id=...&seconds=30` 同时返回:

```
polls / bytes / total / plain_text / unique_speakers
room_stats { online_user_count, online_bucket, online_label, online_series }
top_gifts      [{name, count}]              <- 礼物/表情统计
bracket_tokens {token: count}                <- 全部方括号 token
top_speakers   [{nickname, count, contents}] <- 高频发言用户
speech_total / lottery_excluded             <- 发言频次(已排除福袋口令)
```

### 5.4 protobuf 字段路径 (已反推)

```
<WebcastChatMessage wrapper>
  f1 = 'WebcastChatMessage'
  f2 = payload
      f1.f2 = 消息 id      f1.f3 = room_id
      f2   = User
          f2  = user_id (varint)
          f3  = nickname          <- 昵称
          f9  = 头像/徽章
          f38 = user_id (string)
          f46 = sec_uid 形态串
          f68 = nickname (dup)
      f3   = 弹幕正文              <- 正文
      f9   = { f1: comment_type, f2: 'normal' }
      f15  = 时间戳(秒)
  f3 = msg id
```

解码后真实样本:

```
目光所及皆是你   怎么这么…
饮过千杯…       拉完…
老夏            不许…
皖風            绝不五杀之人
克莱因蓝…       闪现留过…
🐶东西          166 / 6
痞老板          心之钢才是浪人
```

---

## 6. 已排除的原因

| 假设 | 验证 | 结果 |
|------|------|------|
| 签名不适用于 webcast | 换真实参数模板 | **假** —— 6 个端点 sc=0 返回真实数据 |
| GET vs POST | enter 分别 GET/POST | 均 200/0B, 不是方法问题 |
| 缺 `x-secsdk-web-signature` | 手动叠加 32 字符签名 | 仍 0B |
| host 选错 | 三 host 对比 | amemv 回 `url doesn't match` |
| 房间号格式 | `/webcast/room/web/room_id/<RID>/` | 404, 路由不存在 |
| **必须 WebSocket 才有弹幕** | 找 `im/fetch/preview` 长轮询 | **假** —— HTTP 轮询直接拿到 ChatMessage |
| WS 需要 `internal_src` 回传 | 3 种组合实测 | 仍 HTTP 200, 但长轮询已够用 |
| 语料里有 `room/web/enter` | 全语料普查 3068 行 | **没有** —— 该路径是臆造的, 真实客户端根本没调它 |
| SDK JS 里有端点常量 | 扫 45.8 MB Electron `Cache_Data` | 只有本次会话跑过的 3 个端点 + `client-entry` |

> 登录态: `notice_count` 正常返回 (5277 B), sessionid/sid_guard/ttwid/odin_tt 齐全,
> 但 cookie 里**没有 `msToken` / `webid`**, 目前用的是抓包语料里的实抓值。

---

## 7. 二次抓包 (客户端在直播间内) —— 补齐福袋与观众榜

第一份快照是在**首页**抓的,只有 3 个 webcast 端点。
在客户端**进入正在发福袋的直播间**后重抓,得到 730 MB:

```
TTNetCache\disk_cache   460 files  374.1 MB
Cache\Cache_Data        721 files  356.2 MB
hybridElectronRTC        25 files  108.0 MB
```

全量普查后新发现的真实端点:

| 端点 | 状态 |
|------|------|
| `/webcast/lottery/melon/check_user_right/` | ✅ **2767 B** |
| `/webcast/ranklist/audience/` | ✅ **1,445,694 B / 200 人** |
| `/webcast/lottery/melon/lottery_info/` | ❌ 0 B |
| `/webcast/room/web/enter/` | ❌ 0 B (路径真实存在, 复现失败) |
| `/webcast/fansclub/homepage/` | 端点确认, 参数待补 |
| `/webcast/user/me/` · `/webcast/user/relation/update/` | 端点确认, 参数待补 |

### 7.1 第三套参数集 (live_pc)

前两套之外还有一套 —— `version_code=251700` + `enter_from=web_live`:

```
aid=6383  app_name=douyin_web  device_platform=web  language=zh-CN  live_id=1
enter_from=web_live  version_code=251700  webcast_sdk_version=2450
browser_name=Chrome  browser_version=136.0.7103.59  os_name=Windows  os_version=10
```

### 7.2 福袋 `check_user_right`

```
room_id=7697272934636800804  lottery_id=7697276526803176211  anchor_id=104098753597
-> status=2 (进行中)  count_down=600  candidate_num=255241
-> start_time=1792162027  draw_time=1792162627  current_time=1792162820
-> conditions[]  extra_award_lucky_count{}  has_wish_gift=false  hit_black_list=false
-> user_condition: { is_watching, has_command, has_follow, is_fansclub_member,
                     has_gift, fans_level, has_shared, has_help_wish }
```

`user_condition.has_command` = **是否已发过福袋口令**,
这正是"发言频次统计需排除福袋口令"的判定依据。

### 7.3 观众榜 `ranklist/audience`

```
room_id + anchor_id + sec_anchor_id + rank_type=30
-> 1.4 MB, ranks=200
   ranks[i].user.{id_str, nickname, sec_uid, display_id, avatar_thumb}
   ranks[i].{rank, score, exactly_score, delta, first_gift, score_description}
-> total / has_more / label / currency / invisible_total / seats / rules_url
```

### 7.4 `enter` 的真相

第一份语料(首页)里没有 `room/web/enter`,我据此判定"该路径是臆造的" —— **这个判断是错的**。
二次抓包证明它真实存在, 真实参数为:

```
web_rid=<独立ID空间>  enter_type=1  is_need_double_stream=true
version_code=251700  enter_from=web_live
```

但按此复现仍为 200 + 0 字节。`web_rid` 与 `room_id` 是两套 ID
(样本 `web_rid=234136645738` vs `room_id=7697272934636800804`),
用 `room_id` 代入同样 0 字节 —— 说明缺的是 `web_rid` 的映射关系或额外凭据。
**当前不再阻塞主功能**: 其同族的福袋/观众榜/弹幕均已由其它端点覆盖。

---

## 8. 三次抓包 (客户端在**带小黄车**的直播间) —— 礼物体系打通

前两次快照分别在**首页**和**福袋直播间**。第三次在小黄车直播间抓包 (768 MB),
新增 20+ 个真实端点:

| 端点 | 实测结果 |
|------|---------|
| `/webcast/gift/list/` | ✅ **3,605,356 B / 1221 个礼物 / 14 分组** |
| `/webcast/ranklist/paygrade_seats/` | ✅ 21,653 B (付费榜席位) |
| `/webcast/room/interaction/info/` | ✅ 5,578 B (互动配置) |
| `/webcast/room/in_room_banner/` | 端点确认 |
| `/webcast/gift/play/indicator/` · `/webcast/gift/exhibition/home/` · `/rare/` | 端点确认 |
| `/webcast/wish/list/` (心愿单) · `/webcast/luckybox/box/list/` · `/webcast/quiz/list` | 端点确认 |
| `/webcast/ranklist/hour_entrance/` · `/webcast/web/user/layer/` · `/webcast/web/leave/` | 端点确认 |
| `/webcast/fansclub/guard/homepage/` (守护团) · `/webcast/user/me/` · `/webcast/wallet/info/` | 端点确认 |
| `/webcast/privilege/subscribe/info/` · `/webcast/room/short_touch/` · `/webcast/assets/effects/` | 端点确认 |
| `/webcast/feed/` · `/webcast/feed/follow_top/` · `/webcast/time_stamp` | 端点确认 |
| `/webcast/im/fetch/` (非 preview) | ❌ 0 B |
| `/live/promotions/pop/v3/` | ❌ 0 B |

### 8.1 礼物目录结构

```
data.pages[14]  page_type: 1推荐/15?/21/29/2/3/17/5 ...
data.pages[].gifts[]   共 1221 个, 每个 68 个字段
  id / name / describe / diamond_count(音币) / combo(连击) /
  trigger_words[] (触发口令, 115 条去重) / icon / webp_image /
  gift_scene / duration / group_info / for_fansclub / sort_score /
  vip_level / honor_level / is_locked ...
data.gifts_info.gift_group_infos[7]  分组: 一心一意1/完美10/66/188/520/999/1314
data.gifts_info.speedy_gift_id = 463   fansclub_gift_ids / honor_gift_ids
```

音币价位实测: **1 / 99 / 299 / 699 / 3500 / 20000 / 30000** 共 7 档。

### 8.2 `trigger_words` 串起了弹幕与礼物

这解释了 §5.5 的发现 —— 礼物在弹幕里显示为 `[名称]`,
而 `trigger_words` 正是这些 token 的官方定义:

```
墨镜 / 太酷了 / 爱你 / 我爱你 ...  ->  映射到 Thuglife / 爱你你 等真实礼物
```

因此 `collect(with_gifts=True)` 可以把弹幕里的 `[比心]` 还原为
**真实礼物名 + 音币单价**, 并算出该礼物的合计消耗。

### 8.3 小黄车商品仍然锁在 `enter` 里

第三次抓包给出了 `web_rid ↔ room_id` 的**配对样本**
(`271499711435` ↔ `7688653778802723630`), 用它复现 `room/web/enter/`
**仍是 200 + 0 字节**。

该房间 `info_by_scene` 返回:
```
has_commerce_goods = false   sell_goods = false   item_explicit_info = ""
```

说明商品列表**只在 `enter` 的响应里**。二次抓包只命中主站
`ShopDetailSideCard.js` 静态资源, 未命中直播小黄车 API
(商品走电商独立域, 不在 webcast 命名空间)。

---

## 9. 剩余阻塞

### 8.1 `/webcast/room/web/enter/` 仍 0 字节

路径与参数已确认真实存在 (见 §7.4), 但复现仍失败。
**不再阻塞主功能**: 福袋/观众榜/弹幕/在线人数均已由其它端点覆盖。

### 8.2 仍需补齐

- 小黄车商品明细 + 商品详情 (二次抓包只命中主站 `ShopDetailSideCard.js` 静态资源,
  未命中直播小黄车 API; 真数据在电商独立域)
- 直播间分享列表
- `/webcast/lottery/melon/lottery_info/` (0 B, 但 `check_user_right` 已覆盖同样信息)
- `/webcast/fansclub/homepage/` · `/webcast/user/me/` 参数待补
- 私信发送

---

## 9. 复现

```powershell
python -m console.run            # 127.0.0.1:8848

# 直播间
curl "http://127.0.0.1:8848/api/live/follow_feed"
curl "http://127.0.0.1:8848/api/live/room_info?room_id=7697272934636800804"
curl "http://127.0.0.1:8848/api/live/user_status?user_id=104098753597"

# 在线观众榜 (1.4 MB / 200 人)
curl "http://127.0.0.1:8848/api/live/audience_rank?room_id=7697272934636800804&anchor_id=104098753597"

# 福袋 (含 has_command 口令判定)
curl "http://127.0.0.1:8848/api/live/lottery?room_id=7697272934636800804&lottery_id=7697276526803176211&anchor_id=104098753597"

# 实时弹幕 + 礼物 + 在线人数 + 高频发言 (采集窗)
curl "http://127.0.0.1:8848/api/live/chat?room_id=7697272934636800804&seconds=30"

# 实时弹幕 SSE 流
curl -N "http://127.0.0.1:8848/api/live/chat_stream?room_id=7697272934636800804&seconds=60"

# protobuf 字段探针
python -m console.pb_probe --live 7697272934636800804 3
```

### 抓包工具

客户端在直播间时重抓快照 (第一份是首页抓的, 所以只有 3 个 webcast 端点):

```powershell
python _work\snap.py
robocopy "C:\Users\suimi\AppData\Roaming\douyin\TTNetCache\disk_cache" _work\snap2\TTNet /E /R:0 /W:0
robocopy "C:\Users\suimi\AppData\Roaming\douyin\Cache\Cache_Data"      _work\snap2\Cache /E /R:0 /W:0
```

