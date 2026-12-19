# -*- coding: utf-8 -*-
'''analysis_history 离线测试：写入/查询/删除、复刻重跑、脱敏校验。不联网。'''
import asyncio
import json
import os
import tempfile
import unittest

from console import analysis_history as hist


PROFILE = {'sec_uid': 'MS4wLjABAAAA_test', 'nickname': '测试博主',
           'follower_count': 1000}
POSTS = [{'aweme_id': '7001', 'digg_count': 100, 'create_time': 1760000000},
         {'aweme_id': '7002', 'digg_count': 200, 'create_time': 1760100000}]


class AnalysisHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        hist.init_db(os.path.join(self.tmp.name, 't.db'))

    def tearDown(self):
        hist.close_db()
        self.tmp.cleanup()

    def test_save_list_get_delete(self):
        saved = hist.save_analysis('u1', 'creator', 'sec1', None, 'm1',
                                    {'profile': PROFILE, 'posts': POSTS},
                                    {'overview': {'a': 1}})
        rid = saved['report_id']
        lst = hist.list_history('u1', sec_uid='sec1')
        self.assertEqual(lst['total'], 1)
        self.assertEqual(lst['items'][0]['report_id'], rid)
        rec = hist.get_history('u1', rid)
        self.assertEqual(rec['report']['overview']['a'], 1)
        self.assertTrue(rec['created_at_ms'] > 0 and rec['created_at_iso'])
        # 租户隔离：其他用户不可见、不可删（fail-closed）
        self.assertIsNone(hist.get_history('u2', rid))
        self.assertEqual(hist.list_history('u2')['total'], 0)
        self.assertFalse(hist.delete_history('u2', rid))
        self.assertIsNotNone(hist.get_history('u1', rid))
        self.assertTrue(hist.delete_history('u1', rid))
        self.assertIsNone(hist.get_history('u1', rid))

    def test_filters_and_pagination(self):
        for i in range(5):
            hist.save_analysis('u1', 'post', None, 'aw%d' % i, 'm', {}, {})
        page = hist.list_history('u1', scope='post', page=1, page_size=2)
        self.assertEqual(page['total'], 5)
        self.assertEqual(len(page['items']), 2)
        page2 = hist.list_history('u1', scope='post', page=3, page_size=2)
        self.assertEqual(len(page2['items']), 1)
        filtered = hist.list_history('u1', aweme_id='aw1')
        self.assertEqual(filtered['total'], 1)

    def test_sensitive_fields_stripped(self):
        payload = {
            'profile': PROFILE,
            'cookie': 'sid=secret',
            'Authorization': 'Bearer xyz',
            'headers': {'X-Token': 'abc', 'ok': 1},
            'posts': [{'aweme_id': '1', 'access_token': 't'}],
        }
        saved = hist.save_analysis('u1', 'creator', 'sec1', None, 'm', payload, {})
        rec = hist.get_history('u1', saved['report_id'])
        raw = json.dumps(rec, ensure_ascii=False).lower()
        for bad in ('cookie', 'authorization', 'token'):
            self.assertNotIn(bad, raw)
        self.assertEqual(rec['input']['headers']['ok'], 1)
        self.assertNotIn('cookie', rec['input'])

    def test_replay_creates_new_record(self):
        from console.routes import analysis_history as routes
        from console.auth import current_user_var
        saved = hist.save_analysis('u1', 'creator', 'sec1', None, 'm1',
                                   {'profile': PROFILE, 'posts': POSTS},
                                   {'overview': {'a': 1}, 'llm_summary': '旧结论'})
        rid = saved['report_id']
        token = current_user_var.set({'id': 'u1', 'role': 'user'})
        orig_require = routes._require_feature
        routes._require_feature = lambda request, feature: None
        try:
            out = asyncio.run(routes.replay(
                routes.ReplayRequest(report_id=rid), None))
        finally:
            routes._require_feature = orig_require
            current_user_var.reset(token)
        self.assertTrue(out['replay'])
        self.assertEqual(out['original_report_id'], rid)
        new_id = out['new_record']['report_id']
        self.assertNotEqual(new_id, rid)
        new_rec = hist.get_history('u1', new_id)
        self.assertTrue(new_rec['is_replay'])
        self.assertEqual(new_rec['replay_of_report_id'], rid)
        self.assertEqual(new_rec['model_name'], 'm1')
        # 原记录不变、不覆盖
        old_rec = hist.get_history('u1', rid)
        self.assertFalse(old_rec['is_replay'])
        self.assertEqual(old_rec['report']['overview']['a'], 1)
        self.assertEqual(old_rec['created_at_ms'], saved['created_at_ms'])
        # 新旧对比结构
        self.assertIn('metric_changes', out['diff'])
        self.assertIn('conclusion_changes', out['diff'])


if __name__ == '__main__':
    unittest.main()
