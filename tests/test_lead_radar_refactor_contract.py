# -*- coding: utf-8 -*-
"""Contract & behavioral safety-net tests for console.lead_radar refactoring."""
from __future__ import annotations

import inspect
import json
import pathlib
import unittest
from unittest import mock

import console.lead_radar as lr_mod

_BASELINE_PATH = (
    pathlib.Path(__file__).resolve().parent
    / "fixtures"
    / "lead_radar_refactor_baseline.json"
)


class LeadRadarExportContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.baseline = json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))

    def test_all_top_level_symbols_preserved(self) -> None:
        missing = [
            sym
            for sym in self.baseline["top_symbols"]
            if not hasattr(lr_mod, sym)
        ]
        self.assertEqual(missing, [], f"Missing top-level symbols: {missing}")

    def test_all_top_level_function_signatures_preserved(self) -> None:
        for name, meta in self.baseline["top_functions"].items():
            fn = getattr(lr_mod, name)
            self.assertTrue(callable(fn), f"{name} is not callable")
            self.assertEqual(
                str(inspect.signature(fn)),
                meta["signature"],
                f"Signature mismatch for {name}",
            )
            self.assertEqual(
                inspect.iscoroutinefunction(fn),
                meta["is_async"],
                f"Async flag mismatch for {name}",
            )

    def test_lead_radar_service_methods_and_signatures_preserved(self) -> None:
        cls = lr_mod.LeadRadarService
        expected = self.baseline["classes"]["LeadRadarService"]["methods"]
        for mname, meta in expected.items():
            raw = inspect.getattr_static(cls, mname)
            if meta["kind"] == "staticmethod":
                self.assertIsInstance(raw, staticmethod, f"{mname} should be staticmethod")
                fn = raw.__func__
            elif meta["kind"] == "classmethod":
                self.assertIsInstance(raw, classmethod, f"{mname} should be classmethod")
                fn = raw.__func__
            else:
                self.assertTrue(inspect.isfunction(raw), f"{mname} should be method")
                fn = raw
            self.assertEqual(
                str(inspect.signature(fn)),
                meta["signature"],
                f"Method signature mismatch for LeadRadarService.{mname}",
            )
            self.assertEqual(
                inspect.iscoroutinefunction(fn),
                meta["is_async"],
                f"Async flag mismatch for LeadRadarService.{mname}",
            )

    def test_constants_and_presets_preserved(self) -> None:
        self.assertEqual(sorted(lr_mod.LEAD_PRESETS.keys()), self.baseline["preset_keys"])
        self.assertEqual(sorted(lr_mod.VALID_SOURCE_MODES), self.baseline["valid_source_modes"])
        self.assertEqual(sorted(lr_mod.VALID_MATCH_MODES), self.baseline["valid_match_modes"])
        self.assertEqual(sorted(lr_mod.VALID_REPLY_MODES), self.baseline["valid_reply_modes"])
        self.assertEqual(sorted(lr_mod.VALID_LEAD_STATUSES), self.baseline["valid_lead_statuses"])
        self.assertEqual(sorted(lr_mod._HIGH_INTENT_DM_TAGS), self.baseline["high_intent_dm_tags"])


class LeadRadarPureLogicContractTests(unittest.TestCase):
    def test_extract_aweme_ids_and_short_url_monkeypatch(self) -> None:
        with mock.patch.object(
            lr_mod,
            "resolve_short_url",
            return_value=("https://www.douyin.com/video/7400000000000000001?modal_id=2", ""),
        ):
            ids = lr_mod.extract_aweme_ids(
                [
                    "7321456789012345678",
                    "https://www.douyin.com/video/7311111111111111111",
                    "复制打开 https://v.douyin.com/abcDEF/",
                    "7321456789012345678",
                ]
            )
        self.assertEqual(
            ids,
            ["7321456789012345678", "7311111111111111111", "7400000000000000001"],
        )

    def test_score_comment_and_video_comment(self) -> None:
        kws, score, matched = lr_mod.score_comment(
            "北京跑滴滴租车多少钱一个月？怎么入行",
            ["滴滴", "租车"],
            ["骗子"],
        )
        self.assertIn("滴滴", kws)
        self.assertGreaterEqual(score, 60)
        self.assertTrue(matched)

        kws_ex, score_ex, _ = lr_mod.score_comment(
            "骗子中介，跑滴滴", ["滴滴"], ["骗子"]
        )
        self.assertEqual(kws_ex, [])
        self.assertEqual(score_ex, 0)

        vkws, vscore, _ = lr_mod.score_video_comment(
            "请问租车怎么收费", ["租车"], ["骗子"], match_mode="any"
        )
        self.assertIn("租车", vkws)
        self.assertGreater(vscore, 0)

    def test_score_video_relevance(self) -> None:
        rel_good = lr_mod.score_video_relevance(
            {"desc": "北京跑滴滴租车真实收入流水分享，双证合规老司机避坑"},
            ["北京网约车", "滴滴租车"],
            industry="ride_hailing",
        )
        rel_bad = lr_mod.score_video_relevance(
            {"desc": "搞笑段子翻唱舞蹈旅游美食"},
            ["北京网约车"],
            industry="ride_hailing",
        )
        self.assertGreater(rel_good["relevance_score"], rel_bad["relevance_score"])
        self.assertIn("relevance_tier", rel_good)

    def test_intent_classification_and_dm_opener(self) -> None:
        intent = lr_mod.classify_comment_intent("怎么租车，一个月多少钱？求带")
        self.assertIsInstance(intent, dict)
        self.assertTrue(intent.get("intent_tags"))
        opener = lr_mod.build_dm_opener(
            {
                "comment_text": "北京跑网约车租车押金多少？",
                "intent_tags": intent.get("intent_tags"),
                "author_name": "测试司机",
            },
            city="北京",
        )
        self.assertTrue(opener)
        self.assertTrue(lr_mod.safety.classify_output(opener, max_chars=200).ok)

    def test_ip_filter_and_template_rendering(self) -> None:
        self.assertTrue(lr_mod._matches_ip_filter("广东", "深圳"))
        self.assertFalse(lr_mod._matches_ip_filter("浙江", "北京"))
        self.assertTrue(lr_mod._matches_ip_filter("任意", ""))

        rendered = lr_mod.render_topic_template(
            "同在{city}关注{topic}，{nickname}有空交流",
            topic="租车流水",
            nickname="老司机",
            city="北京",
        )
        self.assertIn("北京", rendered)
        fb_topic = lr_mod._fallback_video_topic_comment(
            title="北京跑网约车经验",
            author_name="老司机",
            topic="租车流水",
            city="北京",
        )
        self.assertTrue(fb_topic)
        fb_reply = lr_mod._fallback_lead_reply(
            {"comment_text": "请问租车多少钱", "author_name": "测试司机"},
            {"city": "北京", "industry": "ride_hailing"},
        )
        self.assertTrue(fb_reply)
