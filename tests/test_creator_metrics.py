import unittest

from console.creator_metrics import compute_creator_metrics


class CreatorMetricsTests(unittest.TestCase):
    def test_metrics_and_safe_empty_input(self):
        result = compute_creator_metrics({"followers": 1000, "likes": 50}, [
            {"id": "a", "type": "video", "likes": 100, "views": 1000},
            {"id": "b", "type": "image", "likes": 20, "views": 100},
        ])
        self.assertEqual(result["post_count"], 2)
        self.assertEqual(result["content_mix"]["video_count"], 1)
        self.assertEqual(result["top_posts"][0]["id"], "a")
        empty = compute_creator_metrics(None, [])
        self.assertEqual(empty["engagement_rate"], 0.0)
        self.assertEqual(empty["top_posts"], [])


if __name__ == "__main__":
    unittest.main()
