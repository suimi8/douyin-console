# -*- coding: utf-8 -*-
"""用户批量采集结果可见性回归（batch_user_results）。

全离线：只构造临时 Store 并直调路由/纯函数，不构造 httpx 客户端。
"""
import asyncio
import pathlib
import time

import pytest
from fastapi import HTTPException

from console import api as apimod
from console.store import Store


@pytest.fixture()
def store(tmp_path):
    return Store(str(tmp_path / "ub.db"))


def _row(**kw):
    base = {"task_id": "t1", "batch_id": "b1", "account_id": "acc1",
            "target": "x", "sec_uid": "MS4w", "state": "done",
            "started_at": 1000.0, "finished_at": 1010.0,
            "posts_state": "collected", "posts_count": 3, "posts_claimed": 3,
            "posts_diff": None, "posts_limit_hit": 0, "over_claimed": 0,
            "mix_truncated": 0, "fav_state": "empty", "fav_count": 0,
            "mix_state": "empty", "mix_count": 0}
    base.update(kw)
    return base


def _submit(**kw):
    body = {"task_id": kw.get("task_id", "t1"),
            "batch_id": "b1", "target": "x",
            "sec_uid": kw.get("sec_uid", "MS4w"),
            "state": kw.get("state", "done"),
            "started_at": 1000.0}
    for key, api_key in (("posts", "posts"), ("favorite", "favorite"),
                         ("mix", "mix")):
        if key in kw:
            body[api_key] = apimod.UbItemIn(**kw[key])
    return apimod.UbTaskIn(**body)


def _flatten(task, account="acc1", now=1010.0):
    return apimod._ub_flatten(_submit(**task), account, now)


# ---------------------------------------------------------------- 三态判定
@pytest.mark.parametrize("item,expected", [
    ({"state": "failed", "error": "timeout"}, ("failed", None, "timeout")),
    ({"state": "not_collected", "error": "blocked"},
     ("not_collected", None, "blocked")),
    ({"state": "collected", "error": "partial", "items": ["a"]},
     ("collected", 1, "partial")),
    ({"state": "empty", "items": []}, ("empty", 0, "")),
    ({"state": "collected", "items": ["a", "b"]}, ("collected", 2, "")),
])
def test_state_table(item, expected):
    got = apimod._ub_item_state(apimod.UbItemIn(**item), "posts")
    assert (got["state"], got["count"], got["error"]) == expected


def test_state_table_mix_truncated():
    got = apimod._ub_item_state(
        apimod.UbItemIn(state="collected", items=[str(i) for i in range(20)]),
        "mix")
    assert got["state"] == "collected"
    assert got["count"] == 20
    assert got["truncated"] is True


# ---------------------------------------------------------------- 差额归因
@pytest.mark.parametrize("posts,claimed,done,expected", [
    ({"state": "failed", "count": None, "error": "x"}, 80, True,
     ("not_comparable", False, False)),
    ({"state": "collected", "count": 5, "error": ""}, None, True,
     ("not_comparable", False, False)),
    ({"state": "collected", "count": 100, "error": ""}, 200, True,
     ("reached_limit", True, False)),
    ({"state": "collected", "count": 5, "error": "boom"}, 10, False,
     ("mid_error", False, False)),
    ({"state": "collected", "count": 79, "error": ""}, 80, True,
     ("no_more_pages", False, False)),
    ({"state": "collected", "count": 5, "error": ""}, 10, False,
     ("unexplained", False, False)),
    ({"state": "collected", "count": 12, "error": ""}, 10, True,
     ("unexplained", False, True)),
    ({"state": "collected", "count": 10, "error": ""}, 10, True,
     (None, False, False)),
])
def test_posts_diff_priority(posts, claimed, done, expected):
    got = apimod._ub_posts_diff(posts, claimed, done)
    assert (got["diff"], got["limit_hit"], got["over"]) == expected


def test_diff_79_of_80_is_explained():
    """用户截图场景：79/80 + done + 无错误 → 必带归因，不再静默。"""
    row, _ = _flatten({
        "posts": {"state": "collected", "count": 79, "claimed": 80,
                  "done": True, "items": [str(i) for i in range(79)]},
        "favorite": {"state": "empty", "items": []},
        "mix": {"state": "empty", "items": []}})
    assert row["posts_diff"] == "no_more_pages"
    assert row["state"] == "done"


# ---------------------------------------------------------------- 任务状态机
def test_task_state_done_and_partial():
    row, _ = _flatten({
        "posts": {"state": "collected", "count": 3, "claimed": 3,
                  "done": True, "items": ["a", "b", "c"]},
        "favorite": {"state": "empty", "items": []},
        "mix": {"state": "empty", "items": []}})
    assert row["state"] == "done"
    row2, _ = _flatten({"posts": {"state": "not_collected", "error": "blocked"}})
    assert row2["state"] == "partial"
    row3, items3 = _flatten({"sec_uid": None, "state": "failed"})
    assert row3["state"] == "failed"
    assert items3 == {}


# ---------------------------------------------------------------- 写入语义
def test_finished_at_written_once(store):
    store.user_batch_put(_row(), {"post": ["a"]})
    store.user_batch_put(_row(started_at=2000.0, finished_at=2005.0,
                              state="partial"), {"post": ["a"]})
    got = store.user_batch_task_get("t1")
    assert got["started_at"] == 1000.0
    assert got["finished_at"] == 1010.0
    assert got["state"] == "partial"


def test_conflict_does_not_overwrite(store):
    store.user_batch_put(_row(), {"post": ["a"]})
    res = store.user_batch_put(_row(account_id="acc2"), {})
    assert res["conflict"] is True
    assert store.user_batch_task_get("t1")["account_id"] == "acc1"


def test_atomic_rollback(store, monkeypatch):
    orig = store._conn

    class _Cur:
        def __init__(self, cur):
            self._cur = cur
            self._n = 0

        def execute(self, *a):
            self._n += 1
            if self._n == 3:
                raise RuntimeError("boom")
            return self._cur.execute(*a)

        def fetchone(self):
            return self._cur.fetchone()

        def close(self):
            self._cur.close()

    class _Conn:
        def cursor(self):
            return _Cur(orig.cursor())

        def commit(self):
            orig.commit()

        def rollback(self):
            orig.rollback()

    monkeypatch.setattr(store, "_conn", _Conn())
    with pytest.raises(RuntimeError):
        store.user_batch_put(_row(), {"post": ["a"]})
    monkeypatch.undo()
    assert store.user_batch_task_get("t1") is None


def test_cross_batch_not_overwritten(store):
    store.user_batch_put(_row(task_id="t1"), {"post": ["a", "b"]})
    store.user_batch_put(_row(task_id="t2"), {"post": ["a", "b"]})
    res = store.user_batch_tasks_list("acc1")
    assert res["total"] == 2
    assert {r["task_id"] for r in res["rows"]} == {"t1", "t2"}
    assert store.user_batch_items("t1", "post")["total"] == 2
    assert store.user_batch_items("t2", "post")["total"] == 2


# ---------------------------------------------------------------- 查询与隔离
def test_list_filters(store):
    store.user_batch_put(_row(task_id="t1"), {})
    store.user_batch_put(_row(task_id="t2", account_id="acc2"), {})
    store.user_batch_put(_row(task_id="t3", state="running",
                              started_at=time.time(), finished_at=None), {})
    acc1 = store.user_batch_tasks_list("acc1")
    assert [r["task_id"] for r in acc1["rows"]] == ["t1"]
    assert acc1["total"] == 1
    acc2 = store.user_batch_tasks_list("acc2")
    assert [r["task_id"] for r in acc2["rows"]] == ["t2"]
    assert store.user_batch_tasks_list("acc1")["running_excluded"] == 1


def test_items_api_404_403_legacy(store, monkeypatch):
    monkeypatch.setattr(apimod, "_store", lambda: store)
    store.user_batch_put(_row(), {"post": ["a", "b"]})

    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.user_batch_task_items("nope", "post"))
    assert ei.value.status_code == 404
    assert "任务不存在" in str(ei.value.detail)

    with pytest.raises(HTTPException) as ei2:
        asyncio.run(apimod.user_batch_task_items("t1", "post",
                                                 account_id="other"))
    assert ei2.value.status_code == 403
    assert "无权访问" in str(ei2.value.detail)

    out = asyncio.run(apimod.user_batch_task_items("legacy:MS4w:1", "post"))
    assert out["legacy"] is True
    assert out["items"] == []

    with pytest.raises(HTTPException) as ei3:
        asyncio.run(apimod.user_batch_task_items("t1", "bad"))
    assert ei3.value.status_code == 400


def test_tasks_api_validation(store, monkeypatch):
    monkeypatch.setattr(apimod, "_store", lambda: store)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.user_batch_tasks_query(hours=-1))
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei2:
        asyncio.run(apimod.user_batch_tasks_query(limit=5000))
    assert ei2.value.status_code == 400
    with pytest.raises(HTTPException) as ei3:
        asyncio.run(apimod.user_batch_tasks_query(state="running"))
    assert ei3.value.status_code == 400


def test_tasks_api_lists_and_legacy(store, monkeypatch):
    monkeypatch.setattr(apimod, "_store", lambda: store)
    store.user_batch_put(_row(), {})
    out = asyncio.run(apimod.user_batch_tasks_query(account_id="acc1"))
    assert out["count"] == 1
    assert out["account_scoped"] is True
    assert out["tasks"][0]["task_id"] == "t1"

    legacy_out = asyncio.run(apimod.user_batch_tasks_query(include_legacy=1))
    assert legacy_out["account_scoped"] is False


def test_legacy_scan_marks_unknown(store):
    store.library_upsert_sync("user", "MS4wlegacy", "nick",
                              {"aweme_count": 10}, "user_batch")
    store.library_upsert_sync("post", "p1", "t",
                              {"desc": "d", "author": {"sec_uid": "MS4wlegacy"}},
                              "user_batch")
    rows = store.user_batch_legacy_scan(10)
    assert len(rows) == 1
    row = rows[0]
    assert row["task_id"].startswith("legacy:")
    assert row["posts_state"] == "unknown"
    assert row["posts_diff"] == "not_comparable"
    assert row["legacy"] is True
    assert row["posts_count"] >= 1


def test_upsert_api_writes_snapshot(store, monkeypatch):
    monkeypatch.setattr(apimod, "_store", lambda: store)
    body = apimod.UbTasksIn(tasks=[_submit(
        posts={"state": "collected", "count": 79, "claimed": 80,
               "done": True, "items": [str(i) for i in range(79)]})])
    out = asyncio.run(apimod.user_batch_tasks_upsert(body, account_id="acc1"))
    assert out["written"] == 1
    assert out["tasks"][0]["posts_diff"] == "no_more_pages"
    assert store.user_batch_items("t1", "post")["total"] == 79


def test_new_endpoints_never_call_upstream():
    from console.routes import user_batch as ub_mod

    src = pathlib.Path(ub_mod.__file__).read_text(encoding="utf-8")
    start = src.index("_UB_MAX_ITEMS = 100")
    block = src[start:]
    for word in ("httpx", "aweme_async", "get_http"):
        assert word not in block