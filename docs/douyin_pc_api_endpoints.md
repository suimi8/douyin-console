# 抖音 PC 客户端 8.7.0 — HTTP API 接口清单

> 提取自 `E:\douyin\8.7.0`：`app.asar`（主来源）、配置 JSON、`main.dll`、`sscronet.dll`。
> `lynx.dll` 已排查：确认为渲染引擎（ANGLE/Chromium/Skia/D3D），无业务 API。
> 基址：业务请求默认打到 **`https://www.douyin.com`**（见 prefixes_group / JSB 安全策略）。
> 统计/配置：`https://api.toutiaoapi.com`（appSetting）、`https://mcs.zijieapi.com`（tea/mcs 上报）、海外 `https://maliva-mcs.byteoversea.com`。

## 一、基础配置 / AB / 监控 / 安全（24 个）

- `/api/ArgusAPI`
- `/api/ArgusSecurityManager`
- `/api/global-props/params/resolvedUrl`
- `/aweme/v1/web/ab/params/`
- `/aweme/v1/web/admin/config/`
- `/aweme/v1/web/app/installed/`
- `/aweme/v1/web/brand/ad/impression/`
- `/aweme/v1/web/client/monitor/`
- `/aweme/v1/web/homepage/impression/`
- `/aweme/v1/web/login/ad/free/`
- `/aweme/v1/web/mobile/ab/params/`
- `/aweme/v1/web/page/data/`
- `/aweme/v1/web/pull/notify/`
- `/aweme/v1/web/query/account/type/`
- `/aweme/v1/web/query/ip/location/`
- `/aweme/v1/web/query/user/`
- `/aweme/v1/web/seo/`
- `/aweme/v1/web/social/count/`
- `/aweme/v1/web/test/settings/`
- `/aweme/v1/web/write/impression/`
- `/client/ClientConfig`
- `/client/StrategyWebWhiteList`
- `/log/sentry/`
- `/service/settings/v3/`

## 二、用户资料 / 关注关系（21 个）

- `/aweme/v1/web/commit/follow/request/approve/`
- `/aweme/v1/web/commit/follow/user/`
- `/aweme/v1/web/commit/user/`
- `/aweme/v1/web/familiar/atlist/`
- `/aweme/v1/web/familiar/list/`
- `/aweme/v1/web/follow/default/`
- `/aweme/v1/web/recommend/user/dislike/`
- `/aweme/v1/web/remove/follower/`
- `/aweme/v1/web/user/block/`
- `/aweme/v1/web/user/collect/count/`
- `/aweme/v1/web/user/dashboard/`
- `/aweme/v1/web/user/follower/list/`
- `/aweme/v1/web/user/following/author/`
- `/aweme/v1/web/user/following/category/count/`
- `/aweme/v1/web/user/following/list/`
- `/aweme/v1/web/user/paid_content/get/`
- `/aweme/v1/web/user/profile/other/`
- `/aweme/v1/web/user/profile/scene/`
- `/aweme/v1/web/user/recommend/`
- `/aweme/v1/web/user/set/settings/`
- `/aweme/v1/web/user/settings/`

## 三、视频 / 内容流（28 个）

- `/aweme/v1/following/list/item/seen/`
- `/aweme/v1/watchlater/count/`
- `/aweme/v1/web/aweme/cancel/collect/multi/`
- `/aweme/v1/web/aweme/collect/`
- `/aweme/v1/web/aweme/delete/multi/`
- `/aweme/v1/web/aweme/detail/`
- `/aweme/v1/web/aweme/favorite/`
- `/aweme/v1/web/aweme/listcollection/`
- `/aweme/v1/web/aweme/post/`
- `/aweme/v1/web/aweme/stats/`
- `/aweme/v1/web/cancel/item/digg/multi/`
- `/aweme/v1/web/commit/dislike/item/`
- `/aweme/v1/web/commit/item/digg/`
- `/aweme/v1/web/creator/external/highlight/`
- `/aweme/v1/web/dislike/dimension/update/`
- `/aweme/v1/web/fancy/qrcode/info`
- `/aweme/v1/web/image/upload/token/`
- `/aweme/v1/web/long/video/detail/`
- `/aweme/v1/web/long/video/meta/`
- `/aweme/v1/web/lvideo/clear/history/`
- `/aweme/v1/web/lvideo/query/album/history/`
- `/aweme/v1/web/lvideo/query/history/`
- `/aweme/v1/web/lvideo/spring/list/`
- `/aweme/v1/web/lvideo/submit/history/`
- `/aweme/v1/web/lvideo/theater/banner/`
- `/aweme/v1/web/multi/aweme/detail/`
- `/aweme/v1/web/related/recommend/`
- `/aweme/v2/web/aweme/stats/`

## 四、评论 / 弹幕 / 表情（13 个）

- `/aweme/v1/web/comment/delete/`
- `/aweme/v1/web/comment/digg/`
- `/aweme/v1/web/comment/list/`
- `/aweme/v1/web/comment/list/reply/`
- `/aweme/v1/web/comment/publish/`
- `/aweme/v1/web/danmaku/conf/get/`
- `/aweme/v1/web/danmaku/conf/set/`
- `/aweme/v1/web/danmaku/delete_v2/`
- `/aweme/v1/web/danmaku/digg/`
- `/aweme/v1/web/danmaku/get_v2/`
- `/aweme/v1/web/danmaku/list/`
- `/aweme/v1/web/danmaku/post_v2/`
- `/aweme/v1/web/emoji/list/`

## 五、合集 / 系列 / 歌单合拍（25 个）

- `/aweme/v1/web/collects/list/`
- `/aweme/v1/web/collects/maintain/`
- `/aweme/v1/web/collects/video/list/`
- `/aweme/v1/web/collects/video/move/`
- `/aweme/v1/web/mix/aweme/`
- `/aweme/v1/web/mix/cancel/collect/multi/`
- `/aweme/v1/web/mix/collect/`
- `/aweme/v1/web/mix/detail/`
- `/aweme/v1/web/mix/list/`
- `/aweme/v1/web/mix/listcollection/`
- `/aweme/v1/web/mix/recommend/`
- `/aweme/v1/web/mix/watch/record/`
- `/aweme/v1/web/music/aweme/`
- `/aweme/v1/web/music/collect/`
- `/aweme/v1/web/music/detail/`
- `/aweme/v1/web/music/listcollection/`
- `/aweme/v1/web/series/aweme/`
- `/aweme/v1/web/series/cancel/collect/multi/`
- `/aweme/v1/web/series/card/feed/`
- `/aweme/v1/web/series/collect/`
- `/aweme/v1/web/series/collections/`
- `/aweme/v1/web/series/detail/`
- `/aweme/v1/web/series/list/`
- `/aweme/v1/web/series/watch/record/`
- `/aweme/v1/web/series/watched/list/`

## 六、搜索 / 热榜 / 挑战（8 个）

- `/aweme/v1/web/api/suggest_words/`
- `/aweme/v1/web/challenge/aweme/`
- `/aweme/v1/web/challenge/detail/`
- `/aweme/v1/web/challenge/search/`
- `/aweme/v1/web/commerce/challenge/aweme/`
- `/aweme/v1/web/hot/search/list/`
- `/aweme/v1/web/hot/search/video/list/`
- `/aweme/v1/web/search/sug/`

## 七、电商 / 订单 / 优惠券（17 个）

- `/aweme/v1/web/commerce/order/getUserAuth/`
- `/aweme/v1/web/commerce/order/saveUserAuth/`
- `/aweme/v1/web/content_pay/order/submit`
- `/aweme/v1/web/ecom/order/confirm/`
- `/aweme/v1/web/ecom/order/confirm/edit/`
- `/aweme/v1/web/ecom/order/create/`
- `/aweme/v1/web/ecom/order/detail/`
- `/aweme/v1/web/ecom/order/pay/refresh/`
- `/aweme/v1/web/ecom/order/pay/status/`
- `/aweme/v1/web/ecom/pay/notice/`
- `/aweme/v1/web/ecom/product/detail/saas/pc/`
- `/aweme/v1/web/ecom/product/sku/list/`
- `/aweme/v1/web/ecom/warcraft/api/coupon/commit_follow/`
- `/aweme/v1/web/ecom/warcraft/api/coupon/couponlist/v2/`
- `/aweme/v1/web/ecom/warcraft/api/coupon/manualapply/`
- `/aweme/v2/shop/promotion/pack/`
- `/aweme/v2/shop/promotion/pack/detail/`

## 八、IM / 私信（15 个）

- `/aweme/v1/web/im/conversation/info/other/`
- `/aweme/v1/web/im/recent/sticker/fetch/`
- `/aweme/v1/web/im/recent/sticker/record/`
- `/aweme/v1/web/im/resource/emoticon/search/`
- `/aweme/v1/web/im/resource/list/aggregation/`
- `/aweme/v1/web/im/resource/sticker/collect/`
- `/aweme/v1/web/im/resources/emoticon/trending/`
- `/aweme/v1/web/im/spotlight/relation/`
- `/aweme/v1/web/im/strategy/config/`
- `/aweme/v1/web/im/user/active/config/get`
- `/aweme/v1/web/im/user/active/status/`
- `/aweme/v1/web/im/user/active/update/`
- `/aweme/v1/web/im/user/friend/recommend/`
- `/aweme/v1/web/im/user/group/online/`
- `/aweme/v1/web/im/user/info/`

## 九、地址 / 区域（8 个）

- `/aweme/v1/web/address/disable/`
- `/aweme/v1/web/address/getlist/`
- `/aweme/v1/web/address/save/`
- `/aweme/v1/web/area/area/list/`
- `/aweme/v1/web/area/city/list/`
- `/aweme/v1/web/area/province/list/`
- `/aweme/v1/web/area/street/list/`
- `/aweme/v1/web/locate/post/`

## 十、活动 / 任务 / 挂件（12 个）

- `/aweme/v1/web/activity/banner/`
- `/aweme/v1/web/activity/carnival/billboard/`
- `/aweme/v1/web/activity/carnival/main/`
- `/aweme/v1/web/activity/medal/`
- `/aweme/v1/web/activity/task/`
- `/aweme/v1/web/activity/yayun/match/`
- `/aweme/v1/web/college/entra/`
- `/aweme/v1/web/olympics/data/`
- `/aweme/v1/web/pendant/listByUser/`
- `/aweme/v1/web/pendant/sendToUser/`
- `/aweme/v1/web/pendant/updateStatus/`
- `/aweme/v1/web/summer/activity/receive/`

## 十一、举报 / 反馈（3 个）

- `/aweme/v1/web/oasis/review/`
- `/aweme/v1/web/report/submit/`
- `/aweme/v1/web/report/upload/auth/`

## 十二、直播 / 预约（10 个）

- `/aweme/v1/web/appoint/live/list/`
- `/aweme/v1/web/appoint/living/status/`
- `/aweme/v1/web/appoint/write/`
- `/aweme/v1/web/show/episode/enter/`
- `/aweme/v1/web/show/episode/more_replay/`
- `/aweme/v1/web/show/episode/replay_list/`
- `/aweme/v1/web/show/search/replay_list/`
- `/aweme/v1/web/watched/anchors/`
- `/hot_live`
- `/webcast/gi.test`

## 十三、观看记录 / 稍后再看（6 个）

- `/aweme/v1/web/history/clear/`
- `/aweme/v1/web/history/read/`
- `/aweme/v1/web/history/write/`
- `/aweme/v1/web/watchlater/list/`
- `/aweme/v1/web/watchlater/remove/`
- `/aweme/v1/web/web/binge/watch/`

## 十四、隐私 / 水印 / 壁纸（3 个）

- `/aweme/v1/web/privacy/batch_build_image/`
- `/aweme/v1/web/privacy/batch_convert_image/`
- `/aweme/v1/web/wallpaper/item/`

## 十五、话题墙 / 其他（7 个）

- `/aweme/v1/web/ad/hotspot/`
- `/aweme/v1/web/ad/report`
- `/aweme/v1/web/channel/hotspot/`
- `/aweme/v1/web/external/notification/`
- `/aweme/v1/web/multicast/query/`
- `/aweme/v1/web/multicast/record/`
- `/aweme/v1/web/topic/module/message/wall/publish/`

## 请求方法说明

- 抖音 Web 业务接口（`/aweme/v1/web/**`）绝大多数为 **POST**（带 `a_bogus` / `X-Bogus` 签名参数），少数纯查询为 GET。
- asar 中 `method: 'post'|'GET'` 出现在通用 HTTP 封装层，**未与路径逐条绑定**，故本表不逐条标注方法。
- 惯用规律（未逐条验证，供参考）：
  - **GET 倾向**：`list`、`detail`、`params`、`count`、`settings`、`config`、`getlist`、`query/*`、`search/sug`、`hot/search/list`
  - **POST 倾向**：`commit/*`、`publish`、`report/*`、`save`、`create`、`confirm`、`delete`、`digg`、`follow`、`collect`、`stats`、`submit`
- 客户端还会附加 `device_platform=pc`、`aid=6383`、`cookie` 等公共参数；鉴权/风控依赖 cookie + 签名。

## 主机一览

| 用途 | Host |
|------|------|
| 业务 API 主站 | `www.douyin.com` / `www-hj.douyin.com`（加速） |
| 直播 | `live.douyin.com` |
| 视频 CDN | `v3-web.douyinvod.com` |
| 图片 CDN | `p3-sign.douyinpic.com` 等 |
| 配置下发 | `api.toutiaoapi.com`（appId 430651） |
| 数据上报 | `mcs.zijieapi.com` / `mon.zijieapi.com` |
| 海外上报 | `maliva-mcs.byteoversea.com` |
| 设置（旧） | `api.amemv.com/service/settings/v3` |
| 安全扫描 | `scc.bytedance.com/scc_sdk/url_scan_v4`（main.dll） |
| JSB 包下发 | `jsb.snssdk.com/src/server/v2/package` |
| 更新配置 | `api.toutiaoapi.com` key=`douyin_pc_update` / `windows_update` |

## 附：sscronet.dll 发现的端点（3 个，补充）

来源：`E:\douyin\8.7.0\sscronet.dll`（网络层）。

- `/aweme/v1/ttregion/get_store_idc/` — 获取机房/区域 IDC 信息
- `/get_domains/v5//ttnet/dsa/speed/` — ttnet DSA 测速（域名获取）
- `/ttnet/dsa/speed/` — 同上短路径变体

说明：这 3 条为网络层/区域定位路径，与 `www.douyin.com` 主站业务接口分属不同用途；总路径计数更新为 **202 条**（199 + 3）。


