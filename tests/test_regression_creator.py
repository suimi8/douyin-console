"""Offline creator contract: in-process ASGI, synthetic accounts and two temporary databases."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from console import analysis_history as history
from console.auth import current_user_var
from console.routes import analysis_history, creator_ai, creator_insights
from console.store import Store, TenantScope


AI = '/api/creator/ai'
INSIGHTS = '/api/creator/insights'
SEC = 'MS4wLjABsynthetic00000000'
PROFILE = {'sec_uid': SEC, 'nickname': 'sample', 'follower_count': 2000,
           'total_favorited': 300, 'following_count': 21, 'cookie': 'DO_NOT_STORE'}


class Gateway:
    def __init__(self):
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return {'model_name': 'synthetic', 'content': '{"verdict":"sample summary"}'}


@pytest.fixture
def exercise(tmp_path, monkeypatch):
    monkeypatch.setattr(history, '_conn', None)
    monkeypatch.setattr(history, '_db_path', str(tmp_path / 'reports.db'))
    now = int(time.time())
    raw = [{'aweme_id': 'new', 'create_time': (now - 60) * 1000, 'desc': 'sample',
            'media_type': 68, 'statistics': {'digg_count': 5, 'comment_count': 2,
                                             'share_count': 1, 'collect_count': 3, 'play_count': 50},
            'authorization': 'DO_NOT_STORE'},
           {'aweme_id': 'old', 'create_time': now - 80 * 86400,
            'statistics': {'digg_count': 100, 'collect_count': 100}}]
    app = FastAPI()
    for module in (creator_insights, creator_ai, analysis_history):
        app.include_router(module.router)

    class Collector:
        async def resolve(self, target):
            assert target == SEC
            return {'sec_uid': SEC}

        async def profile_batch(self, target):
            return {'profile': PROFILE}

        async def posts_batch(self, target, **kwargs):
            return {'items': raw}

    calls = []
    features = []

    async def aw(account_id):
        calls.append(account_id)
        return Collector(), None, SimpleNamespace(account_id=account_id)

    def require(feature, request, **kwargs):
        features.append(feature)
        if feature == api.deny or kwargs.get('count', 0) > 50:
            raise HTTPException(403)

    def scope():
        user = current_user_var.get() or {}
        return user.get('id'), user.get('role') == 'admin'

    api = SimpleNamespace(_aw=aw, _tenant_scope=scope, _state={}, _require_feature=require,
                          deny=None, calls=calls, features=features, raw=raw)
    monkeypatch.setattr(creator_insights, '_api', lambda: api)

    async def run(test):
        store = Store(str(tmp_path / 'snapshots.db'))
        api._store = lambda: store
        token = current_user_var.set({'id': 'one', 'role': 'user'})
        store.set_tenant_scope(TenantScope(account_ids=(), owner_id='one', is_admin=False))
        try:
            await store.start()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://localhost') as client:
                await test(client, api)
        finally:
            current_user_var.reset(token)
            store.clear_tenant_scope()
            await store.close()
            history.close_db()

    return lambda test: asyncio.run(run(test))


async def _post(client, path, **body):
    response = await client.post(path, params={'account_id': 'acct'}, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_first_report_snapshot_history_replay_and_delete(exercise):
    async def scenario(client, api):
        snap = await _post(client, INSIGHTS + '/snapshot', target=SEC, persist=True)
        sid = snap['snapshot_id']
        assert snap['metrics']['post_count'] == 2
        row = (await client.get(INSIGHTS + '/snapshots/' + sid)).json()['snapshot']
        assert row['account_id'] == 'acct' and row['metrics'] == snap['metrics']
        assert 'DO_NOT_STORE' not in json.dumps(row)
        result = await _post(client, AI + '/analyze', snapshot_id=sid, use_llm=False, window_days=0)
        assert result['mode'] == 'template' and result['report']['metrics'] == row['metrics']
        assert result['report']['ces']['total_interactions'] == 211
        rid = result['analysis_id']
        listing = (await client.get(AI + '/history', params={'sec_uid': SEC})).json()['history']
        assert listing['total'] == 1 and listing['items'][0]['report_id'] == rid
        rec = (await client.get(AI + '/history/' + rid)).json()['record']
        assert rec['report'] == result['report'] and rec['input']['snapshot_id'] == sid
        assert rec['owner_id'] == 'one'
        assert (await client.delete(INSIGHTS + '/snapshots/' + sid)).status_code == 200
        new = await _post(client, AI + '/replay', report_id=rid)
        assert new['new_record']['replay_of_report_id'] == rid != new['analysis_id']
        assert new['new_report']['window_days'] == 0
        assert new['diff'] == {'metric_changes': [], 'conclusion_changes': []}
        assert (await client.delete(AI + '/history/' + rid)).status_code == 200
        assert (await client.get(AI + '/history/' + rid)).status_code == 404
        assert api.calls == ['acct']
    exercise(scenario)


def test_same_sample_for_online_snapshot_offline_and_judge(exercise):
    async def scenario(client, api):
        snap = await _post(client, INSIGHTS + '/snapshot', target=SEC, persist=True)
        sid = snap['snapshot_id']
        online = await _post(client, AI + '/analyze', target=SEC, window_days=7)
        cached = await _post(client, AI + '/analyze', snapshot_id=sid, window_days=7)
        offline = await _post(client, AI + '/analyze', profile=PROFILE, posts=api.raw, window_days=7,
                              metrics={'followers': 99999}, owner_id='other')
        for result in (online, cached, offline):
            r = result['report']
            assert r['metrics'] == online['report']['metrics']
            assert r['overview']['followers'] == 2000 and r['overview']['post_count'] == 1
            assert r['schedule']['sampled_posts'] == r['forecast']['sample_count'] == 1
            assert r['ces']['total_interactions'] == 11 and r['metrics']['content_mix']['image_count'] == 1
            assert r['metrics']['averages']['collects'] == 3
            assert 'DO_NOT_STORE' not in json.dumps(history.get_history('one', result['analysis_id']))
        judged = await _post(client, AI + '/judge', snapshot_id=sid, window_days=7, use_llm=False)
        assert judged['judge']['generated_by'] == 'template'
        assert judged['payload_summary']['profile']['following'] == 21
        assert judged['payload_summary']['core_metrics']['avg_engagement'] == 11
        assert judged['report']['metrics'] == online['report']['metrics']
        replay = await _post(client, AI + '/replay', analysis_id=judged['analysis_id'])
        assert replay['judge']['sections'] == judged['judge']['sections']
        assert api.calls == ['acct', 'acct']
    exercise(scenario)


def test_month_bounds_and_untrusted_cached_metrics(exercise):
    async def scenario(client, api):
        # A historical row may contain derived numbers from an older or incompatible algorithm.
        post = {'id': 'a', 'created_at': '2024-03-01T00:00:00', 'likes': 9, 'type': 'video'}
        outside = {'id': 'b', 'created_at': '2024-04-01T00:00:00Z', 'likes': 100}
        posts = [post, post, outside]
        row = await api._store().creator_snapshot_save(
            'one', sec_uid=SEC, payload={'profile': PROFILE, 'posts': posts},
            metrics={'post_count': 999, 'followers': 999})
        opts = {'time_from': '2024-03', 'time_to': '2024-03', 'window_days': 0, 'use_llm': False}
        cached = await _post(client, AI + '/judge', snapshot_id=row['id'], **opts)
        offline = await _post(client, AI + '/analyze', profile=PROFILE, posts=posts, **opts)
        assert cached['report']['metrics'] == offline['report']['metrics']
        assert cached['payload_summary']['data_quality']['duplicates_removed'] == 1
        assert cached['payload_summary']['core_metrics']['post_count'] == 1
        assert cached['payload_summary']['profile']['followers'] == 2000
        assert offline['report']['ces']['total_interactions'] == 9
        replay = await _post(client, AI + '/replay', analysis_id=cached['analysis_id'])
        assert replay['payload_summary'] == cached['payload_summary']
        bad = await client.post(INSIGHTS + '/snapshot', json={'target': SEC, 'time_from': '2024-04', 'time_to': '2024-03'})
        assert bad.status_code == 422 and api.calls == []
    exercise(scenario)


def test_feature_scope_and_input_conflicts(exercise):
    async def scenario(client, api):
        for path, body in [('/resolve', {'target': SEC}), ('/snapshot', {'target': SEC}),
                           ('/snapshots/persist', {'sec_uid': SEC}), ('/analyze', {'target': SEC})]:
            r = await client.post(INSIGHTS + path + '?account_id=acct', json=dict(body, account_id='different'))
            assert r.status_code == 422
        for endpoint in ('/analyze', '/judge'):
            for body in ({'target': SEC, 'account_id': 'other'}, {'snapshot_id': 'bad', 'posts': []}, {}):
                assert (await client.post(AI + endpoint + '?account_id=acct', json=body)).status_code == 422
        assert (await client.post(INSIGHTS + '/snapshot', json={'target': SEC, 'max_items': 51})).status_code == 403
        assert api.calls == []
        sid = (await _post(client, INSIGHTS + '/snapshots/persist', sec_uid=SEC, posts=api.raw))['snapshot_id']
        rid = (await _post(client, AI + '/analyze', snapshot_id=sid))['analysis_id']
        gateway = Gateway()
        api._state['llm_router'] = gateway
        assert (await client.get(INSIGHTS + '/snapshots/' + sid + '?account_id=other')).status_code == 422
        assert (await client.get(AI + '/history?account_id=acct')).json()['history']['total'] == 1
        assert (await client.get(AI + '/history?account_id=other')).json()['history']['total'] == 0
        assert (await client.get(AI + '/history/' + rid + '?account_id=other')).status_code == 422
        for endpoint in ('/analyze', '/judge', '/replay'):
            body = {'report_id': rid} if endpoint == '/replay' else {'snapshot_id': sid}
            r = await client.post(AI + endpoint + '?account_id=other', json=dict(body, use_llm=True))
            assert r.status_code == 422
        assert gateway.calls == [] and history.list_history('one')['total'] == 1
        api.deny = 'ai_copywriting'
        assert (await client.post(AI + '/analyze', json={'posts': []})).status_code == 403
        assert (await client.get(AI + '/history')).status_code == 403
        api.deny = 'base_parse'
        assert (await client.post(AI + '/judge', json={'snapshot_id': sid})).status_code == 403
        api.deny = None
        current_user_var.set({'id': 'two', 'role': 'admin'})
        api._store().set_tenant_scope(TenantScope(account_ids=(), owner_id='two', is_admin=True))
        for endpoint in ('/analyze', '/judge'):
            assert (await client.post(AI + endpoint, json={'snapshot_id': sid})).status_code == 404
        assert (await client.get(AI + '/history')).json()['history']['total'] == 0
        assert (await client.get(AI + '/history/' + rid)).status_code == 404
        assert (await client.delete(AI + '/history/' + rid)).status_code == 404
        assert (await client.post(AI + '/replay', json={'report_id': rid})).status_code == 404
        current_user_var.set(None)
        assert (await client.post(AI + '/analyze', json={'profile': {}})).status_code == 401
        assert (await client.get(AI + '/history')).status_code == 401
        assert api.calls == []
    exercise(scenario)


def test_llm_fallback_and_replay(exercise):
    async def scenario(client, api):
        out = await _post(client, AI + '/analyze', profile=PROFILE, posts=api.raw, use_llm=True)
        assert out['mode'] == 'fallback' and out['report']['overview']['summary_source'] == 'template'
        gateway = Gateway()
        api._state['llm_router'] = gateway
        local = await _post(client, AI + '/replay', analysis_id=out['analysis_id'])
        assert local['mode'] == 'template' and local['config_reused']['use_llm'] is False
        assert gateway.calls == []
        new = await _post(client, AI + '/replay', analysis_id=out['analysis_id'], use_llm=True)
        assert new['mode'] == 'llm' and new['new_report']['overview']['summary_source'] == 'llm'
        assert new['diff']['conclusion_changes'] == [{'field': 'overview.summary', 'changed': True}]
        assert len(gateway.calls) == 1 and 'DO_NOT_STORE' not in json.dumps(gateway.calls)
        assert gateway.calls[0][1]['user_key'] == 'web:one:creator'
        local = await _post(client, AI + '/replay', analysis_id=new['analysis_id'])
        assert local['mode'] == 'template' and len(gateway.calls) == 1
        judged = await _post(client, AI + '/judge', profile=PROFILE, posts=api.raw, use_llm=True)
        assert judged['mode'] == 'llm' and len(gateway.calls) == 2
        local_judge = await _post(client, AI + '/replay', analysis_id=judged['analysis_id'])
        assert local_judge['mode'] == 'template' and len(gateway.calls) == 2

        async def broken(*args, **kwargs):
            raise RuntimeError('DO_NOT_STORE')
        gateway.chat = broken
        failed = await _post(client, AI + '/analyze', profile=PROFILE, use_llm=True)
        assert failed['mode'] == 'fallback' and 'DO_NOT_STORE' not in json.dumps(failed)
    exercise(scenario)
