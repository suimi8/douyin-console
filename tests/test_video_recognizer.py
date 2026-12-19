# -*- coding: utf-8 -*-
"""抖音视频内容全自动识别引擎与 CommentAI 自动识别联动单元测试。"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from console import video_recognizer as vr
from console.comment_ai import CommentAI


class _FakeAwemeClient:
    async def aweme_detail(self, aweme_id: str):
        return {
            "aweme_id": aweme_id,
            "desc": "下班推开门这一幕真的太治愈了 #金毛 #萌宠日常",
            "author": {"nickname": "金毛豆豆爸"},
            "music": {"title": "轻松日常纯音乐"},
            "text_extra": [{"hashtag_name": "金毛"}, {"hashtag_name": "萌宠日常"}],
            "video": {
                "duration": 18000,
                "origin_cover": {"url_list": ["https://p3-sign.douyinpic.com/fake-cover.jpg"]},
            },
            "statistics": {"digg_count": 3200, "comment_count": 120},
        }

    async def comments_batch(self, aweme_id: str, max_items: int = 6):
        return {
            "items": [
                {"text": "这金毛叼拖鞋的眼神太乖了"},
                {"text": "我家狗只负责拆家不负责拿拖鞋"},
                {"text": "太羡慕了"},
            ]
        }


class _FakeRouter:
    def __init__(self):
        self.seen_messages = []
        self.reg = None

    async def chat(self, messages, **kwargs):
        self.seen_messages.append(messages)
        return {
            "ok": True,
            "content": "开门看见金毛叼拖鞋迎过来，养狗的人真的懂这种治愈感",
            "model_name": "claude-sonnet-5-5",
        }


class _FakeSettings:
    def get(self, key, default=None):
        return default


def test_looks_like_video_ref():
    assert vr.looks_like_video_ref("7456123456789012345") is True
    assert vr.looks_like_video_ref("https://v.douyin.com/iY8abc123/") is True
    assert vr.looks_like_video_ref("4.82 复制打开抖音 https://v.douyin.com/abc/") is True
    assert vr.looks_like_video_ref("https://www.douyin.com/video/7456123456789012345") is True
    assert vr.looks_like_video_ref("我家金毛每天在门口等我下班") is False
    assert vr.looks_like_video_ref("爱狗人士") is False


def test_recognize_video_multi_signal_and_cache(monkeypatch):
    vr._CACHE.clear()
    monkeypatch.setattr(
        vr,
        "_recognize_visual_frames",
        AsyncMock(return_value="玄关门口一只金毛犬摇尾巴仰头，嘴里叼着一双灰色拖鞋迎接主人回家"),
    )

    async def _run():
        ac = _FakeAwemeClient()
        res = await vr.recognize_video(
            "https://www.douyin.com/video/7456123456789012345",
            ac=ac,
            with_vision=True,
            with_comments=True,
        )
        assert res["ok"] is True
        assert res["aweme_id"] == "7456123456789012345"
        assert res["author"] == "金毛豆豆爸"
        assert "金毛" in res["tags"]
        assert "AI 画面视觉识别" in res["signals"]
        assert "评论区热议焦点" in res["signals"]
        assert "叼着一双灰色拖鞋" in res["visual_summary"]
        assert "画面内容：" in res["recognized_summary"]
        assert "评论区网友在聊：" in res["recognized_summary"]

        # 二次命中 30 分钟缓存
        res2 = await vr.recognize_video("7456123456789012345", ac=ac, with_vision=True)
        assert res2["ok"] is True and res2["cached"] is True

    asyncio.run(_run())


def test_preview_reply_auto_recognizes_pasted_video_link(monkeypatch):
    vr._CACHE.clear()
    monkeypatch.setattr(
        vr,
        "_recognize_visual_frames",
        AsyncMock(return_value="一只金毛犬在玄关门口叼着拖鞋摇尾巴等主人"),
    )

    async def _run():
        router = _FakeRouter()
        cai = CommentAI(
            store=None,
            settings=_FakeSettings(),
            router_getter=lambda: router,
            aw_getter=AsyncMock(return_value=_FakeAwemeClient()),
        )
        res = await cai.preview_reply(
            "acc_1",
            "爱狗人士",
            aweme_desc="https://www.douyin.com/video/7456123456789012345",
            mode="other_video",
            topic_prompt="爱狗人士",
            auto_recognize=True,
        )
        assert res["ok"] is True
        assert res["mode"] == "other_video"
        assert res["recognized_video"] is not None
        assert res["recognized_video"]["aweme_id"] == "7456123456789012345"
        assert "叼着拖鞋" in res["aweme_desc"]
        assert router.seen_messages
        user_msg = router.seen_messages[0][-1]["content"]
        assert "叼着拖鞋" in user_msg
        assert "爱狗人士" in user_msg

    asyncio.run(_run())


def test_standalone_other_video_batch_preview_and_publish_gate(monkeypatch):
    vr._CACHE.clear()
    monkeypatch.setattr(
        vr,
        "_recognize_visual_frames",
        AsyncMock(return_value="一只金毛犬委屈巴巴地坐在床边地垫上等主人起床"),
    )

    class _PubAweme(_FakeAwemeClient):
        def __init__(self):
            self.published = []

        async def comment_publish(self, aweme_id: str, text: str, **kwargs):
            self.published.append((aweme_id, text))
            return {"ok": True, "status_code": 0, "cid": "c_other_123", "transport": "protocol"}

    class _CfgSettings:
        def __init__(self, allow_write: bool, dry_run: bool):
            self.data = {
                "security.allow_write": allow_write,
                "comment_ai.dry_run": dry_run,
            }

        def get(self, key, default=None):
            return self.data.get(key, default)

    async def _run():
        ac = _PubAweme()
        router = _FakeRouter()
        # 1. 演练预览模式（自动识别 + 活人观众评论，绝不发布）
        cai_safe = CommentAI(
            store=None,
            settings=_CfgSettings(allow_write=False, dry_run=True),
            router_getter=lambda: router,
            aw_getter=AsyncMock(return_value=ac),
        )
        prev = await cai_safe.preview_other_videos_batch(
            "acc_1",
            [{"aweme_id": "7713434190134806890"}],
            reply_mode="ai_topic",
            topic_prompt="爱狗人士",
            auto_recognize=True,
        )
        assert prev["ok"] is True and prev["ready_count"] == 1
        assert prev["items"][0]["comment_text"]
        assert ac.published == []

        # 2. 话术库轮播预览
        tpl_prev = await cai_safe.preview_other_videos_batch(
            "acc_1",
            [{"aweme_id": "7713434190134806890", "author": "豆豆爸", "title": "金毛日常", "recognized_summary": "金毛日常"}],
            reply_mode="template_batch",
            topic_prompt="养狗",
            templates=["{author}家这只也太可爱了，{topic}人看不得这个"],
            auto_recognize=False,
        )
        assert tpl_prev["ok"] is True
        assert "豆豆爸" in tpl_prev["items"][0]["comment_text"]

        # 3. 总闸未开时拦截真实批量发评
        blocked = await cai_safe.publish_other_videos_batch(
            "acc_1",
            [{"aweme_id": "7713434190134806890", "comment_text": "快起来遛遛它吧"}],
            confirm=True,
            min_interval_s=0.01,
            max_interval_s=0.01,
        )
        assert blocked["blocked"] is True and blocked["sent"] == 0
        assert ac.published == []

        # 4. 总闸放行 + confirm=True 时正常发评
        cai_live = CommentAI(
            store=None,
            settings=_CfgSettings(allow_write=True, dry_run=False),
            router_getter=lambda: router,
            aw_getter=AsyncMock(return_value=ac),
        )
        sent = await cai_live.publish_other_videos_batch(
            "acc_1",
            [{"aweme_id": "7713434190134806890", "comment_text": "快起来遛遛它吧~"}],
            confirm=True,
            min_interval_s=0.01,
            max_interval_s=0.01,
        )
        assert sent["ok"] is True and sent["sent"] == 1
        assert ac.published == [("7713434190134806890", "快起来遛遛它吧")]

    asyncio.run(_run())
