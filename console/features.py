"""功能能力注册表 —— 控制台的分类布局与状态真源。

每个功能声明:
  id / name / category / desc
  backend    对应实现位置 (protocol/douyin_client_v5.py 或 console/live.py)
  status     ready   已实现且实测可用
             probe   实现路径已知, 但依赖未验证 (需真实 room_id 探测)
             blocked 存在硬依赖缺失
             derived 由其它功能的数据派生
  needs      依赖清单 (用于 UI 提示"还差什么")
  probe_key  探测用的端点名
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

# ---- 功能分类 (对应控制台左侧导航) ----
CATEGORIES = [
    {"key": "video",      "name": "视频作品",   "icon": "film"},
    {"key": "image_text", "name": "图文作品",   "icon": "image"},
    {"key": "live_room",  "name": "直播间",     "icon": "video"},
    {"key": "realtime",   "name": "实时互动",   "icon": "zap"},
    {"key": "live_ecom",  "name": "直播电商",   "icon": "shopping-bag"},
    {"key": "im",         "name": "私信",       "icon": "message-square"},
    {"key": "ai",         "name": "AI 能力",    "icon": "zap"},
    {"key": "analytics",  "name": "互动分析",   "icon": "bar-chart"},
]

STATUS_LABEL = {
    "ready":   "可用",
    "probe":   "待验证",
    "blocked": "阻塞",
    "derived": "派生",
}


@dataclass
class Feature:
    id: str
    name: str
    category: str
    desc: str
    backend: str
    status: str
    needs: List[str] = field(default_factory=list)
    probe_key: Optional[str] = None

    def public(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status_label"] = STATUS_LABEL.get(self.status, self.status)
        return d


# 已确认存在于本地抓取清单的 webcast 端点 (out/cacheurls/all_urls.txt)
KNOWN_WEBCAST_PATHS = [
    ("live_follow_feed",  "/webcast/web/feed/follow/",                 "关注的开播列表"),
    ("live_user_status",  "/webcast/distribution/check_user_live_status/", "用户是否在直播"),
    ("live_room_scene",   "/webcast/room/info_by_scene/",               "直播间信息(按场景)"),
    ("live_setting",      "/webcast/setting/",                          "直播配置"),
    ("live_dress_list",   "/webcast/dress/list/",                       "装扮列表"),
]

# 直播间核心 API 族 —— 本地抓取清单中缺失, 需用真实 room_id 探测确认
PROBE_TARGETS = [
    ("live_enter",        "/webcast/room/web/enter/",        "进入直播间(房间信息/在线/点赞基线)"),
    ("live_comment_list", "/webcast/room/web/comment/list/",  "直播评论历史"),
    ("live_user_list",    "/webcast/room/web/user_list/",     "在线用户列表"),
    ("live_gift_list",    "/webcast/room/web/gift/list/",     "礼物列表"),
    ("live_rank_list",    "/webcast/room/web/ranklist/",      "榜单"),
    ("live_product_list", "/webcast/room/web/product/list/",  "小黄车商品列表"),
    ("live_product_anchor", "/webcast/room/web/anchors/product/", "主播带货锚点"),
    ("live_lottery",      "/webcast/room/web/lottery/list/",  "福袋"),
    ("live_share",        "/webcast/room/web/share/list/",    "分享记录"),
    ("ws_endpoint",       "/webcast/room/web_socket/",        "WebSocket 弹幕/礼物/点赞/进场长连"),
]


FEATURES: List[Feature] = [
    # ---------- 视频作品 ----------
    Feature("video_detail", "抖音视频解析", "video",
            "按 aweme_id 或短链解析单个视频, 返回作者/文案/媒体地址/统计",
            "protocol/douyin_client_v5.py: detail(), detail_by_short_url(), pick_video()",
            "ready"),
    Feature("video_user_posts", "用户作品列表", "video",
            "分页拉取指定 sec_uid 的作品, 支持图文/视频混合",
            "protocol/douyin_client_v5.py: user_posts()", "ready"),
    Feature("video_user_favorites", "用户喜欢列表", "video",
            "分页拉取指定 sec_uid 的喜欢(需登录态)",
            "protocol/douyin_client_v5.py: user_favorites()", "ready"),
    Feature("video_mix", "作品合集", "video",
            "合集列表与合集内视频",
            "protocol/douyin_client_v5.py: user_mixes(), mix_videos(), mix_episode_map()",
            "ready"),
    Feature("video_download", "媒体下载", "video",
            "视频/图片原片下载落盘",
            "protocol/douyin_client_v5.py: download_post_media(), download_posts()",
            "ready"),
    Feature("video_search", "搜索与推荐流", "video",
            "关键词搜索(实测 2.65 MB)/ 推荐流 / 热搜榜",
            "protocol/douyin_client_v5.py: search(), feed(), hot_search()",
            "ready"),

    # ---------- 图文作品 ----------
    Feature("image_text_post", "抖音图文解析", "image_text",
            "识别图文作品(is_image_post)并提取全部图片原图地址",
            "protocol/douyin_client_v5.py: is_image_post(), pick_images()",
            "ready"),
    Feature("image_text_download", "图文原图下载", "image_text",
            "图文作品图片批量下载",
            "protocol/douyin_client_v5.py: download_post_images(), download_image()",
            "ready"),

    # ---------- 直播间 ----------
    Feature("live_room_info", "直播间信息", "live_room",
            "房间/主播/标题/在线人数/开播状态/流地址 (实测 71 KB, 161 字段)",
            "console/live.py: room_info() -> /webcast/room/info_by_scene/", "ready"),
    Feature("live_setting", "直播全局配置", "live_room",
            "直播全局配置/风控阈值/玩法开关 (实测 sc=0, 584 KB)",
            "console/live.py: live_setting()", "ready"),
    Feature("live_dress_list", "直播装扮列表", "live_room",
            "直播装扮/礼物样式配置 (实测 sc=0, 1.42 MB)",
            "console/live.py: dress_list()", "ready"),
    Feature("live_follow_feed", "关注开播列表", "live_room",
            "当前账号关注的主播开播列表 (实测 21 个房间, 1.2 MB)",
            "console/live.py: follow_feed() -> www.douyin.com", "ready",
            needs=["需要账号网页登录态有效（未登录时上游回 20003、房间数为 0）"]),
    Feature("live_user_status", "开播状态检测", "live_room",
            "判断指定 uid 是否在直播 (实测 sc=0, 返回 user_live 明细)",
            "console/live.py: user_live_status()", "ready"),
    Feature("live_room_scene", "直播间场景信息", "live_room",
            "同 room_info 的场景入口 (已并入 live_room_info)",
            "console/live.py: room_info()", "ready"),
    Feature("live_stream_url", "直播流地址", "live_room",
            "拉流地址与分辨率档位 (stream_url.default_resolution)",
            "console/live.py: room_info().data.stream_url", "ready"),
    Feature("live_publish", "开播/推流", "live_room",
            "仓库无开播/推流实现，仅支持拉流与录像；开播需官方客户端", "—", "blocked"),

    # ---------- 实时互动 ----------
    Feature("live_danmaku", "弹幕实时获取", "realtime",
            "直播间实时弹幕 (实测: HTTP 增量长轮询 + protobuf 解码, 昵称/正文/用户ID/时间戳全解出)",
            "console/chat.py: ChatPoller -> /webcast/im/fetch/preview/", "ready"),
    Feature("live_gift", "直播间礼物", "realtime",
            "礼物统计 (实测: 礼物以 [名称] 混入弹幕正文, 经 trigger_word_map 映射为真实礼物; "
            "可输出每种礼物的音币单价与合计消耗)",
            "console/chat.py: collect().top_gifts (with_gifts=True)", "ready",
            needs=["已通"]),
    Feature("live_gift_catalog", "礼物全量目录", "realtime",
            "礼物目录 (实测 3.6 MB / 1221 个礼物 / 14 分组 / 115 条触发口令 / "
            "音币 1~30000 共 7 档价位)",
            "console/live.py: gift_catalog() -> /webcast/gift/list/", "ready"),
    Feature("live_gift_paygrade", "付费贡献榜", "realtime",
            "付费榜席位 (实测 stalls[]: 用户/昵称/分数/礼物数)",
            "console/live.py: paygrade_seats() -> /webcast/ranklist/paygrade_seats/",
            "ready"),
    Feature("live_interaction", "互动配置", "realtime",
            "直播间互动玩法配置与点赞图标 (实测 5.5 KB, 9 个字段)",
            "console/live.py: interaction_info() -> /webcast/room/interaction/info/",
            "ready"),
    Feature("live_online_count", "直播间在线用户", "realtime",
            "实时在线观众数 (实测 359840, 来自 RoomStatsMessage; 分档显示串 10万+在线观众)",
            "console/chat.py: collect().room_stats.online_user_count", "ready",
            needs=["完整观众名单/贡献榜需另找端点"]),
    Feature("live_like", "直播间点赞", "realtime",
            "点赞事件同协议 (WebcastLikeMessage), 已具备解码能力",
            "console/chat.py: event 分类", "ready",
            needs=["解码能力已具备, 需选高热度房间验证实际触发"]),
    Feature("live_comment", "直播间评论", "realtime",
            "实时弹幕即直播间评论流 (WebcastChatMessage 已通)",
            "console/chat.py: ChatPoller", "ready",
            needs=["历史分页 (旧 /webcast/room/web/comment/list/ 为 404) 待另找端点"]),
    Feature("live_audience_rank", "直播间在线用户", "realtime",
            "在线观众榜/贡献榜 (实测 1.4 MB / 200 人: nickname/user_id/sec_uid/score/rank; "
            "总数见 room_stats.online_user_count)",
            "console/live.py: audience_ranklist() -> /webcast/ranklist/audience/", "ready"),
    Feature("live_share", "直播间分享", "realtime",
            "分享链接：room_info 的 4 个分享字段服务端恒为空，分享地址由 "
            "owner.web_rid 推导为 https://live.douyin.com/<web_rid>；"
            "已接入直播数据面板「分享」tab，可一键复制",
            "console/live.py: share_info() -> /api/live/share_info", "ready"),

    # ---------- 直播电商 ----------
    Feature("live_product_list", "小黄车商品列表", "live_ecom",
            "小黄车商品列表 (端点 /live/promotions/page/)：分页、商品标题/封面/"
            "公开参考价/库存状态；已接入直播数据面板「小黄车」tab",
            "console/live.py: cart_list() -> /api/live/cart", "ready",
            needs=["房间需实际挂载小黄车商品（has_commerce_goods=true）",
                   "需要账号网页登录态有效（未登录时上游回 10001010A，"
                   "接口会把原因与提示原样返回）",
                   "当前账号下服务端不返回具体库存数，只返回有货/无货状态"]),
    Feature("live_product_detail", "小黄车商品详情", "live_ecom",
            "按 promotion_id 拉商品详情：详情图 + 商品属性表 + 跳转链接；"
            "已接入商品行内「详情」弹窗",
            "console/live.py: product_detail() -> /api/live/product", "ready",
            needs=["需要账号网页登录态有效（未登录时回 10001010A）",
                   "详情接口不含价格/库存，价格用 SEO 公开商品卡补参考价"]),

    # ---------- 私信 ----------
    Feature("live_lottery", "直播间福袋", "live_room",
            "福袋详情与参与资格 (实测 2767 B: status/count_down/candidate_num/conditions; "
            "user_condition.has_command = 是否已发过福袋口令, 用于发言频次排除)",
            "console/live.py: lottery_rights() -> /webcast/lottery/melon/check_user_right/",
            "ready"),
    Feature("im_send_live_user", "私信直播间用户", "im",
            "按直播间观众 UID 发送私信：已有会话可直接解析 short_id+ticket 并发送；"
            "陌生人首聊受服务端 /v2/conversation/create 限制（上游未开放）",
            "console/im_send.py: IMSender.send_text(); /api/im/send_to_uid", "ready",
            needs=["已有会话可直接发",
                   "需要账号网页登录态有效（IM HTTP 会话失效时回 unexepcted "
                   "session length，改用 PC 客户端导入或重新登录）",
                   "真实发送需 dry_run=false + confirm=true + "
                   "security.allow_write=true",
                   "陌生人首聊: 服务端 create 接口未开放，接口会如实返回 unresolved"]),
    Feature("im_conversation", "私信会话列表", "im",
            "会话列表/消息/未读数与自动回复队列",
            "console/im.py: conversations() / messages(); console/api.py", "ready"),

    # ---------- AI 能力 ----------
    Feature("ai_my_content", "我的内容", "ai",
            "登录账号自己的作品/日常/推荐/收藏/喜欢/足迹",
            "console/api.py: /api/me/content; console/aweme_async.py", "ready",
            needs=["有效登录态（profile/self）",
                   "日常 PC Web 无独立端点，按作品流 is_story 过滤"]),
    Feature("ai_comment_reply", "评论区 AI 自动回复", "ai",
            "碎米人设 + 多轮上下文 + 内容安全边界 + 草稿/人工确认/发布闸门",
            "console/comment_ai.py; /api/comment_ai/*", "ready",
            needs=["comment_ai.enabled", "security.allow_write",
                   "comment_ai.dry_run=false", "comment_ai.require_approval=false"]),
    Feature("ai_dm_reply", "私信 AI 自动回复", "ai",
            "复用碎米人设与安全层，保留原有六道发送保护",
            "console/im_reply.py; /api/im/auto_reply", "ready",
            needs=["im.auto_reply_enabled", "im.kill_switch=false"]),
    Feature("ai_web_assistant", "Web AI 助手", "ai",
            "每用户一条会话、历史上下文、DuckDuckGo 联网检索",
            "console/ai_chat.py; /api/ai/chat", "ready"),
    Feature("ai_websearch", "DuckDuckGo 联网搜索", "ai",
            "无需 API Key；html/lite/instant 三通道降级 + 缓存 + 限流",
            "console/websearch.py; /api/websearch", "ready"),
    Feature("ai_deepseek_web", "DeepSeek 网页端 Provider", "ai",
            "复制重构 deepseek 网页端反代：token/PoW/SSE/多账号/单会话复用",
            "console/deepseek_web/*; /api/llm/deepseek/*", "ready",
            needs=["pip install curl_cffi wasmtime", "chat.deepseek.com token"]),

    # ---------- 互动分析 ----------
    Feature("danmaku_frequency", "弹幕发送频次", "analytics",
            "按用户聚合弹幕发送频次(自动排除福袋口令)",
            "console/chat.py: collect().speech_total / lottery_excluded", "ready",
            needs=["已随 /api/live/chat 一并返回"]),
    Feature("active_speaker", "高频发言用户", "analytics",
            "按发言条数排名高频发言用户",
            "console/chat.py: collect().top_speakers", "ready",
            needs=["已随 /api/live/chat 一并返回"]),
]


def by_category() -> List[Dict[str, Any]]:
    out = []
    for c in CATEGORIES:
        items = [f.public() for f in FEATURES if f.category == c["key"]]
        out.append({
            **c,
            "features": items,
            "counts": {
                "total": len(items),
                "ready": sum(1 for f in items if f["status"] == "ready"),
                "probe": sum(1 for f in items if f["status"] == "probe"),
                "blocked": sum(1 for f in items if f["status"] == "blocked"),
                "derived": sum(1 for f in items if f["status"] == "derived"),
            },
        })
    return out


def all_features() -> List[Dict[str, Any]]:
    return [f.public() for f in FEATURES]


def summary() -> Dict[str, Any]:
    n = len(FEATURES)
    return {
        "total": n,
        "ready": sum(1 for f in FEATURES if f.status == "ready"),
        "probe": sum(1 for f in FEATURES if f.status == "probe"),
        "blocked": sum(1 for f in FEATURES if f.status == "blocked"),
        "derived": sum(1 for f in FEATURES if f.status == "derived"),
    }
