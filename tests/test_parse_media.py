# -*- coding: utf-8 -*-
"""Tests for the transport-free image-text normalisation helpers."""
from __future__ import annotations

import unittest

from console import parse_media


class FirstUrlTest(unittest.TestCase):
    def test_accepts_dict_list_and_string(self) -> None:
        url = "https://p3.douyinpic.com/a.jpeg"
        self.assertEqual(parse_media.first_url({"url_list": ["", url]}), url)
        self.assertEqual(parse_media.first_url(["ftp://no", url]), url)
        self.assertEqual(parse_media.first_url(url), url)
        self.assertEqual(parse_media.first_url({"url_list": ["not-a-url"]}), "")


class ImagePostTest(unittest.TestCase):
    def setUp(self) -> None:
        self.img1_jpeg = "https://p3.douyinpic.com/1.jpeg"
        self.img1_webp = "https://p3.douyinpic.com/1.webp"
        self.img2_png = "https://p3.douyinpic.com/2.png"
        self.img2_webp = "https://p3.douyinpic.com/2.webp"
        self.aweme = {
            "aweme_id": "7000000000000000001",
            "aweme_type": 68,
            "images": [
                {
                    "url_list": [self.img1_webp],
                    "download_url_list": [self.img1_jpeg],
                    "width": 1080,
                    "height": 1440,
                },
                {
                    "url_list": [self.img2_webp],
                    "download_url_list": [self.img2_png],
                    "width": 1200,
                    "height": 1600,
                },
                # Same URL as image 1: must not inflate the gallery.
                {
                    "url_list": [self.img1_jpeg],
                    "download_url_list": [self.img1_jpeg],
                    "width": 1080,
                    "height": 1440,
                },
            ],
        }

    def test_normalize_images_is_clean_and_prefers_originals(self) -> None:
        urls = parse_media.normalize_images(self.aweme)
        self.assertEqual(urls, [self.img1_jpeg, self.img2_png])
        self.assertTrue(all(isinstance(u, str) and u.startswith("https://") for u in urls))
        self.assertFalse(any("original" in u or u.startswith("1") for u in urls))

    def test_image_items_have_metadata(self) -> None:
        items = parse_media.pick_image_items(self.aweme)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0], {
            "index": 1,
            "url": self.img1_jpeg,
            "width": 1080,
            "height": 1440,
            "ext": ".jpeg",
            "kind": "original",
        })
        self.assertEqual(items[1]["index"], 2)
        self.assertEqual(items[1]["url"], self.img2_png)
        self.assertEqual(items[1]["width"], 1200)
        self.assertEqual(items[1]["height"], 1600)
        self.assertEqual(items[1]["ext"], ".png")

    def test_falls_back_to_image_infos(self) -> None:
        aweme = {
            "aweme_type": 68,
            "images": [],
            "image_infos": [{
                "url_list": ["https://p3.douyinpic.com/fallback.webp"],
                "download_url_list": ["https://p3.douyinpic.com/fallback.jpg"],
                "width": 800,
                "height": 1200,
            }],
        }
        self.assertTrue(parse_media.has_image_post(aweme))
        self.assertEqual(
            parse_media.normalize_images(aweme),
            ["https://p3.douyinpic.com/fallback.jpg"],
        )
        self.assertEqual(parse_media.pick_image_items(aweme)[0]["ext"], ".jpg")


class CompatibilityShimTest(unittest.TestCase):
    def test_legacy_pick_images_tuple(self) -> None:
        picked = [(1, "original", 1080, 1440, ".jpeg", "https://x/1.jpg")]
        self.assertEqual(
            parse_media.image_urls_from_pick(picked),
            ["https://x/1.jpg"],
        )

    def test_dict_items_and_deduplication(self) -> None:
        picked = [
            {"index": 1, "url": "https://x/1.jpg"},
            {"index": 2, "url": "https://x/1.jpg"},
            {"index": 2, "url": "https://x/2.png"},
            {"index": 3, "url": "javascript:alert(1)"},
        ]
        self.assertEqual(
            parse_media.image_urls_from_pick(picked),
            ["https://x/1.jpg", "https://x/2.png"],
        )


class SlimAwemeTest(unittest.TestCase):
    def test_image_post_uses_music_fallback_not_video_play_url(self) -> None:
        music_url = "https://music.douyin.com/background.mp3"
        aweme = {
            "aweme_id": "7000000000000000001",
            "desc": "image post",
            "aweme_type": 68,
            "create_time": 1700000000,
            "author": {"uid": "42", "nickname": "alice",
                       "avatar_thumb": {"url_list": ["https://x/avatar.jpg"]}},
            "statistics": {"digg_count": 7},
            "video": {
                "play_addr": {"url_list": [music_url]},
                "duration": 12345,
            },
            "images": [{
                "url_list": ["https://p3.douyinpic.com/pic.webp"],
                "download_url_list": ["https://p3.douyinpic.com/pic.jpeg"],
                "width": 1080,
                "height": 1440,
            }],
            "music": {"title": "song", "author": "artist", "duration": 12345},
        }
        slim = parse_media.slim_aweme(aweme)
        self.assertTrue(slim["has_images"])
        self.assertEqual(slim["play_url"], "")
        self.assertEqual(slim["music"]["play_url"], music_url)
        self.assertEqual(slim["images"], ["https://p3.douyinpic.com/pic.jpeg"])
        self.assertEqual(slim["image_items"][0]["ext"], ".jpeg")
        self.assertEqual(slim["cover"], "https://p3.douyinpic.com/pic.jpeg")
        self.assertEqual(slim["aweme_id"], "7000000000000000001")
        self.assertEqual(slim["type"], 68)
        self.assertEqual(slim["duration"], 12345)
        self.assertIn("play_addr", slim["video_keys"])

    def test_video_post_keeps_video_play_url_and_music(self) -> None:
        video_url = "https://v.douyin.com/video.mp4"
        music_url = "https://music.douyin.com/music.mp3"
        aweme = {
            "aweme_id": "7000000000000000002",
            "aweme_type": 0,
            "video": {
                "play_addr": {"url_list": [video_url]},
                "cover": {"url_list": ["https://x/cover.jpg"]},
                "duration": 10000,
                "bit_rate": [],
            },
            "music": {"title": "music", "play_url": {"url_list": [music_url]}},
            "images": [],
        }
        slim = parse_media.slim_aweme(aweme)
        self.assertFalse(slim["has_images"])
        self.assertEqual(slim["play_url"], video_url)
        self.assertEqual(slim["images"], [])
        self.assertEqual(slim["image_items"], [])
        self.assertEqual(slim["music"]["play_url"], music_url)


if __name__ == "__main__":
    unittest.main()
