# -*- coding: utf-8 -*-
"""P0 地基 1/3: SQLite 持久化层。

设计要点
--------
* WAL 模式 + 单写协程: SQLite 写并发是瓶颈, 因此所有写操作走
  ``Store.writer_loop()`` 这一条 asyncio 队列, 避免 "database is locked"。
* 批量提交: 高频写入 (弹幕/采样) 先进入内存批缓冲, 攒够 batch 或超时间
  再一次性 executemany, 显著降低 fsync 次数。
* 原始表 + 聚合表双写: 原始数据保留 30 天, 1 分钟聚合保留 1 年,
  兼顾"全量留痕供 AI 分析"与长期存储成本。
* 全表统一 ``ts`` (epoch 秒), 便于时序查询。

所有对外方法都是 async, 由调用方 await。
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import (Any, Dict, FrozenSet, Iterable, List, Optional, Sequence,
                    Tuple)

log = logging.getLogger("console.store")

# accounts 明文敏感表的历史列名（只用于启动审计，绝不出值）
_LEGACY_ACCOUNT_SECRET_COLUMNS = ("cookies", "sign_material")

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

-- ---------------------------------------------------------------- 设置
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,          -- JSON
    updated_at  REAL NOT NULL,
    updated_by  TEXT
);

-- ---------------------------------------------------------------- 游标
-- 断点续采: (account_id, user_posts:123) -> {"cursor": "...", "has_more": 1}
CREATE TABLE IF NOT EXISTS cursors (
    account_id  TEXT NOT NULL DEFAULT '',
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    platform    TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (account_id, key)
);

-- ---------------------------------------------------------------- 账号
-- ⚠ DEPRECATED (AUD-07, 2026-10-29)
--   * 全仓 0 处对本表执行 INSERT / SELECT / UPDATE，即 0 处写入、0 处读取
--     （唯一例外是 Store 启动时的 ``COUNT(*)`` 行数自检，见 _scan_legacy_accounts）；
--   * 账号凭据已迁到 ``console/data/accounts.json``（SecretBox 文件级加密）；
--   * ``cookies`` / ``sign_material`` 为本表内的**明文敏感列**，禁止新增读写；
--   * 保留建表语句仅为兼容历史库文件，表结构不再演进。
CREATE TABLE IF NOT EXISTS accounts (
    account_id  TEXT PRIMARY KEY,
    label       TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    cookies     TEXT NOT NULL,          -- JSON, 本地敏感数据
    sign_material TEXT,                  -- JSON
    usable      INTEGER,
    missing     TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

-- ---------------------------------------------------------------- 采集任务
CREATE TABLE IF NOT EXISTS collection_tasks (
    task_id     TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,          -- room / user / keyword ...
    target      TEXT NOT NULL,
    account_id  TEXT,
    state       TEXT NOT NULL,          -- running / stopped / error / done
    error       TEXT,
    stats       TEXT,                   -- JSON 累计统计
    started_at  REAL,
    updated_at  REAL NOT NULL,
    platform    TEXT NOT NULL DEFAULT 'douyin'
);

-- ---------------------------------------------------------------- 视频/图文统计时序
CREATE TABLE IF NOT EXISTS aweme_stats (
    aweme_id     TEXT NOT NULL,
    collected_at REAL NOT NULL,
    author_id    TEXT,
    nickname     TEXT,
    media_type   INTEGER,               -- 0 视频 2 图文 68 视频-图文混合
    title        TEXT,
    create_time  REAL,
    duration_ms  INTEGER,
    digg_count     INTEGER,
    comment_count  INTEGER,
    share_count    INTEGER,
    collect_count  INTEGER,
    play_count     INTEGER,
    download_count INTEGER,
    forward_count  INTEGER,
    owner_id    TEXT,                   -- 租户归属 (多租户隔离)
    PRIMARY KEY (aweme_id, collected_at)
);
CREATE INDEX IF NOT EXISTS ix_aweme_time   ON aweme_stats(collected_at);
CREATE INDEX IF NOT EXISTS ix_aweme_author ON aweme_stats(author_id);

-- ---------------------------------------------------------------- 直播间采样时序
CREATE TABLE IF NOT EXISTS room_samples (
    account_id  TEXT NOT NULL DEFAULT '',
    room_id     TEXT NOT NULL,
    ts          REAL NOT NULL,
    title       TEXT,
    anchor_id   TEXT,
    anchor_name TEXT,
    status      INTEGER,
    online_user_count INTEGER,
    online_bucket     TEXT,
    stat_unlabeled_6  INTEGER,
    danmaku_total     INTEGER,          -- 窗口内弹幕总数
    danmaku_speech    INTEGER,          -- 排除福袋口令后
    danmaku_rate_per_min REAL,          -- 每分钟发言条数
    unique_speakers   INTEGER,
    show_cart   INTEGER,
    -- 累计点赞。⚠ room_info(info_by_scene) 的 like_count 对 web 观众恒为 0,
    -- 只有 /webcast/room/enter/ 下发真实值 (单调递增), 由 collector 补采。
    like_count  INTEGER,
    PRIMARY KEY (account_id, room_id, ts)
);

-- ---------------------------------------------------------------- 弹幕
CREATE TABLE IF NOT EXISTS danmaku (
    account_id TEXT NOT NULL DEFAULT '',
    room_id   TEXT NOT NULL,
    msg_id    TEXT NOT NULL,
    ts        REAL NOT NULL,
    user_id   TEXT,
    nickname  TEXT,
    content   TEXT,
    is_lottery INTEGER NOT NULL DEFAULT 0,
    tokens    TEXT,                     -- JSON 数组: 正文里的 [token]
    PRIMARY KEY (account_id, room_id, msg_id)
);

-- ---------------------------------------------------------------- 礼物 (从弹幕 token 提取)
CREATE TABLE IF NOT EXISTS gift_events (
    account_id  TEXT NOT NULL DEFAULT '',
    room_id     TEXT NOT NULL,
    ts          REAL NOT NULL,
    token       TEXT NOT NULL,
    gift_name   TEXT,
    gift_id     INTEGER,
    diamond_count INTEGER,
    diamond_total INTEGER,
    nickname    TEXT,
    user_id     TEXT,
    PRIMARY KEY (account_id, room_id, ts, token, user_id)
);

-- ---------------------------------------------------------------- 榜单快照
CREATE TABLE IF NOT EXISTS rank_snapshots (
    account_id  TEXT NOT NULL DEFAULT '',
    room_id     TEXT NOT NULL,
    rank_type   TEXT NOT NULL,
    collected_at REAL NOT NULL,
    rank_index  INTEGER,
    user_id     TEXT,
    nickname    TEXT,
    score       REAL,
    display_id  TEXT,
    sec_uid     TEXT,
    raw         TEXT,                   -- JSON
    PRIMARY KEY (account_id, room_id, rank_type, collected_at, user_id)
);

-- ---------------------------------------------------------------- 福袋
CREATE TABLE IF NOT EXISTS lottery_snapshots (
    account_id    TEXT NOT NULL DEFAULT '',
    room_id       TEXT NOT NULL,
    lottery_id    TEXT NOT NULL,
    collected_at  REAL NOT NULL,
    status        INTEGER,
    start_time    REAL,
    draw_time     REAL,
    count_down    INTEGER,
    candidate_num INTEGER,
    my_has_command INTEGER,
    my_is_watching INTEGER,
    my_has_follow   INTEGER,
    my_has_gift     INTEGER,
    raw           TEXT,
    PRIMARY KEY (account_id, room_id, lottery_id, collected_at)
);

-- ---------------------------------------------------------------- 用户主页快照
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id      TEXT NOT NULL,
    collected_at REAL NOT NULL,
    sec_uid      TEXT,
    nickname     TEXT,
    signature    TEXT,
    aweme_count  INTEGER,
    follower_count INTEGER,
    following_count INTEGER,
    total_favorited INTEGER,
    ip_location  TEXT,
    raw          TEXT,
    owner_id     TEXT,                  -- 租户归属 (多租户隔离)
    platform     TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (user_id, collected_at)
);

-- ---------------------------------------------------------------- 1 分钟降采样
CREATE TABLE IF NOT EXISTS room_1m (
    account_id TEXT NOT NULL DEFAULT '',
    room_id  TEXT NOT NULL,
    bucket   INTEGER NOT NULL,          -- ts // 60 * 60
    online_avg REAL, online_max INTEGER, online_min INTEGER, online_samples INTEGER,
    danmaku_total INTEGER, danmaku_speech INTEGER, unique_speakers INTEGER,
    gift_diamond_total INTEGER,
    PRIMARY KEY (account_id, room_id, bucket)
);

-- ---------------------------------------------------------------- 事件日志 (插件总线审计)
CREATE TABLE IF NOT EXISTS event_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    topic     TEXT NOT NULL,
    room_id   TEXT,
    payload   TEXT NOT NULL,
    source    TEXT,
    account_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_evt_ts    ON event_log(ts);
CREATE INDEX IF NOT EXISTS ix_evt_topic ON event_log(topic, ts);

-- ------------------------------------------------- LLM: provider / model / key 池
-- 凭据密文只落 credentials.secret_encrypted; 明文永不进库。
CREATE TABLE IF NOT EXISTS llm_providers (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'openai_compatible',
    base_url        TEXT NOT NULL,
    headers         TEXT,                   -- JSON 附加头 (如 anthropic-version)
    enabled         INTEGER NOT NULL DEFAULT 1,
    probe_interval_s INTEGER NOT NULL DEFAULT 300,
    probe_timeout_s INTEGER NOT NULL DEFAULT 15,
    probe_mode      TEXT NOT NULL DEFAULT 'auto',  -- auto/models/chat
    fail_streak     INTEGER NOT NULL DEFAULT 0,
    total_calls     INTEGER NOT NULL DEFAULT 0,
    total_tokens    INTEGER NOT NULL DEFAULT 0,
    last_ok_at      REAL,
    last_fail_at    REAL,
    cooldown_until  REAL,
    state           TEXT NOT NULL DEFAULT 'unknown', -- unknown/ok/cooldown/open
    note            TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_models (
    id              TEXT PRIMARY KEY,
    provider_id     TEXT NOT NULL,
    model_name      TEXT NOT NULL,
    display_name    TEXT,
    enabled         INTEGER NOT NULL DEFAULT 0,   -- 选中=启用
    priority        INTEGER NOT NULL DEFAULT 100,  -- 兜底链顺序 (小者优先)
    max_tokens      INTEGER NOT NULL DEFAULT 2048,
    temperature     REAL NOT NULL DEFAULT 0.3,
    total_calls     INTEGER NOT NULL DEFAULT 0,
    total_tokens    INTEGER NOT NULL DEFAULT 0,
    fail_count      INTEGER NOT NULL DEFAULT 0,
    last_ok_at      REAL,
    last_fail_at    REAL,
    last_http_status INTEGER,
    note            TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_model_prov ON llm_models(provider_id, priority);

CREATE TABLE IF NOT EXISTS llm_credentials (
    id              TEXT PRIMARY KEY,
    provider_id     TEXT NOT NULL,
    label           TEXT,
    secret_encrypted TEXT NOT NULL,          -- Fernet/AES-GCM 密文
    secret_masked   TEXT NOT NULL,          -- sk-p••••3f9a
    secret_tail     TEXT NOT NULL,          -- 后 4 位 (检索用)
    state           TEXT NOT NULL DEFAULT 'active', -- active/cooldown/revoked
    weight          INTEGER NOT NULL DEFAULT 1,
    fail_count      INTEGER NOT NULL DEFAULT 0,
    cooldown_until  REAL,
    probe_interval_s INTEGER,                -- NULL=用 provider 的
    total_calls     INTEGER NOT NULL DEFAULT 0,
    total_prompt_tokens   INTEGER NOT NULL DEFAULT 0,
    total_completion_tokens INTEGER NOT NULL DEFAULT 0,
    last_http_status INTEGER,
    last_error_kind TEXT,
    note_reason     TEXT,
    last_ok_at      REAL,
    last_fail_at    REAL,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_cred_prov ON llm_credentials(provider_id, state);

CREATE TABLE IF NOT EXISTS llm_probe_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    target_type TEXT NOT NULL,       -- provider/model/credential
    target_id   TEXT NOT NULL,
    ok          INTEGER NOT NULL,
    http_status INTEGER,
    latency_ms  REAL,
    error_kind  TEXT,
    step        TEXT,                   -- 测活走的端点: models / chat
    message     TEXT
);
CREATE INDEX IF NOT EXISTS ix_probe_ts ON llm_probe_log(ts);
CREATE INDEX IF NOT EXISTS ix_probe_tgt ON llm_probe_log(target_type, target_id, ts);

-- ------------------------------------------------- IM: 会话 / 消息 (P5)
CREATE TABLE IF NOT EXISTS im_conversations (
    account_id        TEXT NOT NULL,
    conversation_id   TEXT NOT NULL,
    peer_uid          TEXT,
    peer_sec_uid      TEXT,
    conversation_short_id INTEGER,
    conv_type         INTEGER,
    ext               TEXT,                     -- JSON
    create_time       REAL,
    update_time       REAL,
    synced_at         REAL NOT NULL,
    nickname          TEXT,                     -- 对方昵称（由 peer_sec_uid 反查）
    avatar            TEXT,                     -- 对方头像 URL
    profile_at        REAL,                     -- 昵称最近解析时间
    pinned            INTEGER NOT NULL DEFAULT 0, -- 置顶（本地或服务端 #51.7/#51.12）
    pinned_at         REAL,                     -- 置顶时间（秒, 服务端毫秒已归一）
    muted             INTEGER,                  -- 服务端 #51.6 免打扰
    favorite          INTEGER,                  -- 服务端 #51.11 收藏
    platform          TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (account_id, conversation_id)
);
CREATE INDEX IF NOT EXISTS ix_im_conv_peer
    ON im_conversations(account_id, peer_uid);

CREATE TABLE IF NOT EXISTS im_messages (
    account_id        TEXT NOT NULL,
    server_message_id TEXT NOT NULL,
    conversation_id   TEXT,
    conversation_short_id INTEGER,
    message_type      INTEGER,
    sender_uid        TEXT,
    sec_sender        TEXT,
    content           TEXT,
    ext               TEXT,                     -- JSON
    create_time       REAL,
    msg_version       INTEGER,
    status            INTEGER,
    synced_at         REAL NOT NULL,
    platform          TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (account_id, server_message_id)
);
CREATE INDEX IF NOT EXISTS ix_im_msg_conv
    ON im_messages(account_id, conversation_id, create_time);
CREATE INDEX IF NOT EXISTS ix_im_msg_time
    ON im_messages(account_id, create_time);

-- --------------------------------------------- IM 自动回复审计 / 人工队列 (P7)
CREATE TABLE IF NOT EXISTS im_auto_replies (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id        TEXT NOT NULL,
    conversation_id   TEXT,
    peer_uid          TEXT,
    in_message_id     TEXT,
    in_text           TEXT,
    out_text          TEXT,
    status            TEXT NOT NULL,          -- sent / pending / failed / skipped
    reason            TEXT,
    model             TEXT,
    error             TEXT,
    created_at        REAL NOT NULL,
    sent_at           REAL,
    resolved_at       REAL,
    resolved_by       TEXT,
    platform          TEXT NOT NULL DEFAULT 'douyin'
);
CREATE INDEX IF NOT EXISTS ix_im_ar_status
    ON im_auto_replies(account_id, status, created_at);
CREATE INDEX IF NOT EXISTS ix_im_ar_peer
    ON im_auto_replies(account_id, peer_uid, created_at);
CREATE INDEX IF NOT EXISTS ix_im_ar_in_msg
    ON im_auto_replies(account_id, in_message_id);

-- F3 (2026-10-21): 自动回复会话级防重记账 (同一会话不止回)。
-- 一条入站消息被 AutoReplier 处理过 (无论 sent/skipped/pending/failed) 就落一行;
-- (cid, msg_id) 防同消息重处理, (cid, MAX(in_create_time)) 做"同轮水位",
-- 早于水位的后续批次一律视为已处理过, 防止一次同步就串行回复一串历史消息。
CREATE TABLE IF NOT EXISTS im_reply_log (
    account_id      TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    msg_id          TEXT NOT NULL,
    in_create_time  REAL,               -- 入站消息 create_time (已归一成秒)
    engine          TEXT,
    text_hash       TEXT,
    status          TEXT NOT NULL,      -- sent / pending / failed / skipped
    sent_at         REAL,
    created_at      REAL NOT NULL,
    platform        TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (account_id, conversation_id, msg_id)
);
CREATE INDEX IF NOT EXISTS ix_im_reply_log_time
    ON im_reply_log(account_id, conversation_id, in_create_time);

-- ------------------------------------------------------ AI 分析报告 (P3-b)
CREATE TABLE IF NOT EXISTS ai_reports (
    id              TEXT PRIMARY KEY,
    task            TEXT NOT NULL,
    room_id         TEXT,
    account_id      TEXT,
    output_format   TEXT NOT NULL,
    model           TEXT,
    provider        TEXT,
    summary         TEXT,
    rendered        TEXT,                      -- markdown/html/text 成品
    payload         TEXT,                      -- 结构化 JSON
    elapsed_ms      INTEGER,
    created_at      REAL NOT NULL,
    platform        TEXT NOT NULL DEFAULT 'douyin'
);
CREATE INDEX IF NOT EXISTS ix_ai_report_task
    ON ai_reports(task, created_at);
CREATE INDEX IF NOT EXISTS ix_ai_report_time
    ON ai_reports(created_at);

-- ------------------------------------------------- 本地资料库 (便于移植: 单文件 SQLite)
-- 已获取的解析结果按类别落库, 重启/换机后仍可浏览、导出、导入。
CREATE TABLE IF NOT EXISTS library_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,           -- video / image_text / user / post / favorite / mix
    item_id     TEXT NOT NULL,           -- aweme_id / sec_uid / mix_id
    title       TEXT,
    payload     TEXT NOT NULL,           -- JSON: 裁剪后的完整对象
    source      TEXT,                    -- parse / user_batch / discover / manual
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    owner_id    TEXT,                    -- 租户归属 (多租户隔离)
    platform    TEXT NOT NULL DEFAULT 'douyin',
    -- 唯一键含 owner_id: 否则两个租户存同一个 aweme_id 会互相覆盖
    UNIQUE(owner_id, kind, item_id)
);
CREATE INDEX IF NOT EXISTS ix_library_kind
    ON library_items(kind, updated_at);
CREATE INDEX IF NOT EXISTS ix_library_title
    ON library_items(title);

-- ------------------------------------------------- 用户批量采集任务快照
-- 与 library_items 分工: 此处只存任务元数据与三态/差额归因, 作品正文仍在 library_items。
CREATE TABLE IF NOT EXISTS user_batch_tasks (
    task_id         TEXT PRIMARY KEY,
    batch_id        TEXT NOT NULL,
    account_id      TEXT NOT NULL DEFAULT '',
    target          TEXT NOT NULL,
    sec_uid         TEXT,
    nickname        TEXT,
    display_id      TEXT,
    state           TEXT NOT NULL
                    CHECK (state IN ('pending','running','done','partial','failed')),
    posts_state     TEXT
                    CHECK (posts_state IS NULL OR posts_state IN
                           ('collected','empty','not_collected','failed')),
    fav_state       TEXT
                    CHECK (fav_state IS NULL OR fav_state IN
                           ('collected','empty','not_collected','failed')),
    mix_state       TEXT
                    CHECK (mix_state IS NULL OR mix_state IN
                           ('collected','empty','not_collected','failed')),
    posts_count     INTEGER,
    fav_count       INTEGER,
    mix_count       INTEGER,
    posts_claimed   INTEGER,
    posts_diff      TEXT
                    CHECK (posts_diff IS NULL OR posts_diff IN
                           ('reached_limit','no_more_pages','mid_error',
                            'unexplained','not_comparable')),
    posts_limit_hit INTEGER NOT NULL DEFAULT 0,
    over_claimed    INTEGER NOT NULL DEFAULT 0,
    mix_truncated   INTEGER NOT NULL DEFAULT 0,
    err_posts       TEXT,
    err_fav         TEXT,
    err_mix         TEXT,
    err             TEXT,
    started_at      REAL NOT NULL,
    finished_at     REAL,
    elapsed_ms      INTEGER,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    platform        TEXT NOT NULL DEFAULT 'douyin'
);
CREATE INDEX IF NOT EXISTS ix_ubt_account_finished
    ON user_batch_tasks(account_id, finished_at DESC);
CREATE INDEX IF NOT EXISTS ix_ubt_account_secuid_finished
    ON user_batch_tasks(account_id, sec_uid, finished_at DESC);
CREATE INDEX IF NOT EXISTS ix_ubt_batch
    ON user_batch_tasks(batch_id);
CREATE INDEX IF NOT EXISTS ix_ubt_state
    ON user_batch_tasks(state);

-- ------------------------------------------------- 用户批量采集 任务↔条目关联
-- 只存关联与顺序, 正文 join library_items; 同一作品在不同批次各自独立。
CREATE TABLE IF NOT EXISTS user_batch_results (
    task_id    TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('post','favorite','mix')),
    item_id    TEXT NOT NULL,
    position   INTEGER NOT NULL,
    created_at REAL NOT NULL,
    owner_id   TEXT,
    platform   TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (task_id, kind, item_id)
);
CREATE INDEX IF NOT EXISTS ix_ubr_task_kind_pos
    ON user_batch_results(task_id, kind, position);

-- ---------------------------------------------------------------- 插件注册表
CREATE TABLE IF NOT EXISTS plugins (
    plugin_id  TEXT PRIMARY KEY,
    name       TEXT,
    version    TEXT,
    author     TEXT,
    description TEXT,
    permissions TEXT,                   -- JSON 数组
    manifest   TEXT NOT NULL,           -- 原始 manifest.json
    state      TEXT NOT NULL DEFAULT 'installed', -- installed/enabled/disabled/broken
    review     TEXT,                    -- JSON: 自动校验 + AI 研判结果
    installed_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

-- ------------------------------------------------- 评论 AI（作品评论区自动回复）
CREATE TABLE IF NOT EXISTS comment_ai_targets (
    account_id   TEXT NOT NULL,
    aweme_id     TEXT NOT NULL,
    desc         TEXT,
    enabled      INTEGER NOT NULL DEFAULT 1,
    last_scan_at REAL,
    last_error   TEXT,
    PRIMARY KEY (account_id, aweme_id)
);

CREATE TABLE IF NOT EXISTS comment_ai_jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id   TEXT NOT NULL,
    aweme_id     TEXT NOT NULL,
    aweme_desc   TEXT,
    cid          TEXT NOT NULL,
    parent_cid   TEXT,
    root_cid     TEXT,
    peer_uid     TEXT,
    peer_name    TEXT,
    in_text      TEXT,
    out_text     TEXT,
    status       TEXT NOT NULL,        -- sent/pending/draft/failed/skipped
    reason       TEXT,
    model        TEXT,
    error        TEXT,
    created_at   REAL NOT NULL,
    sent_at      REAL,
    resolved_at  REAL,
    resolved_by  TEXT,
    UNIQUE(account_id, cid)
);
CREATE INDEX IF NOT EXISTS ix_comment_job_status
    ON comment_ai_jobs(account_id, status, created_at);
CREATE INDEX IF NOT EXISTS ix_comment_job_aweme
    ON comment_ai_jobs(account_id, aweme_id, created_at);

-- ------------------------------------------------- AI Web 助手（每用户一条会话）
CREATE TABLE IF NOT EXISTS ai_chat_sessions (
    user_key      TEXT PRIMARY KEY,
    title         TEXT,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    message_count INTEGER NOT NULL DEFAULT 0,
    reset_at      REAL
);
CREATE INDEX IF NOT EXISTS ix_ai_chat_updated
    ON ai_chat_sessions(updated_at);

CREATE TABLE IF NOT EXISTS ai_chat_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_key   TEXT NOT NULL,
    role       TEXT NOT NULL,          -- user / assistant / system
    content    TEXT NOT NULL,
    meta       TEXT,                   -- JSON: model/search/sources/usage
    created_at REAL NOT NULL,
    owner_id   TEXT                    -- 租户归属 (多租户隔离)
);
CREATE INDEX IF NOT EXISTS ix_ai_chat_msg
    ON ai_chat_messages(user_key, created_at);

-- ------------------------------------------------- DeepSeek Web 会话（每用户一条）
CREATE TABLE IF NOT EXISTS ds_web_sessions (
    provider_id     TEXT NOT NULL,
    user_key        TEXT NOT NULL,
    credential_id   TEXT,
    chat_session_id TEXT,
    last_message_id INTEGER,
    sent_user_count INTEGER NOT NULL DEFAULT 0,
    history_sig     TEXT,
    system_sig      TEXT,
    title           TEXT,
    model           TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    PRIMARY KEY (provider_id, user_key)
);
CREATE INDEX IF NOT EXISTS ix_ds_web_updated
    ON ds_web_sessions(updated_at);

-- ------------------------------------------------- 登录账号自己的内容缓存
CREATE TABLE IF NOT EXISTS my_content (
    account_id TEXT NOT NULL,
    kind       TEXT NOT NULL,          -- posts/daily/recommend/favorites/likes/history
    item_id    TEXT NOT NULL,
    title      TEXT,
    payload    TEXT NOT NULL,
    updated_at REAL NOT NULL,
    platform   TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (account_id, kind, item_id)
);
CREATE INDEX IF NOT EXISTS ix_my_content_kind
    ON my_content(account_id, kind, updated_at);

-- --------------------------- 直播引擎 (R7 房管 / R9 福袋审计 / R1 自动私信 / R5 礼物)
CREATE TABLE IF NOT EXISTS live_moderators (
    account_id TEXT NOT NULL DEFAULT '',
    room_id    TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    role       TEXT NOT NULL,               -- anchor / moderator
    nickname   TEXT,
    source     TEXT,                        -- room_info.admin_user_ids / room_info.owner / collector.anchor_id(推断)
    inferred   INTEGER NOT NULL DEFAULT 1,  -- 1=推断层(仅房间内能自证的映射) / 0=实测字段
    evidence   TEXT,                        -- JSON: 证据说明
    updated_at REAL NOT NULL,
    PRIMARY KEY (account_id, room_id, user_id, role)
);
CREATE INDEX IF NOT EXISTS ix_live_mod_room
    ON live_moderators(account_id, room_id, role);

CREATE TABLE IF NOT EXISTS live_lottery_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  TEXT NOT NULL DEFAULT '',
    room_id     TEXT NOT NULL,
    lottery_id  TEXT NOT NULL,
    decision    TEXT NOT NULL,               -- join_allowed / join_attempted / joined /
                                             -- skip:hit_black_list / skip:fansclub_not_met / ...
    reasons     TEXT,                        -- JSON 数组: 逐条决策原因
    gathers     TEXT,                        -- JSON: lottery/user_condition/conditions 证据摘要
    status_code INTEGER,                     -- check_user_right 的 status_code (43913 坑留痕)
    ts          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_live_lot_log
    ON live_lottery_log(account_id, room_id, lottery_id, ts);

CREATE TABLE IF NOT EXISTS live_autodm_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id   TEXT NOT NULL DEFAULT '',
    room_id      TEXT NOT NULL,
    user_id      TEXT NOT NULL,
    nickname     TEXT,
    decision     TEXT NOT NULL,              -- sent / skipped / failed / dry_run
    reason       TEXT,                       -- threshold_met / already_sent / moderator / ...
    speech_count INTEGER,
    threshold    INTEGER,
    text_preview TEXT,                       -- 模板渲染结果 (真发与预览同文本, 不含凭据)
    ts           REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_live_adm_user
    ON live_autodm_log(account_id, room_id, user_id, ts);
CREATE INDEX IF NOT EXISTS ix_live_adm_ts
    ON live_autodm_log(account_id, ts);

CREATE TABLE IF NOT EXISTS live_gifts (
    account_id    TEXT NOT NULL DEFAULT '',
    room_id       TEXT NOT NULL,
    msg_id        TEXT NOT NULL,
    ts            REAL NOT NULL,
    user_id       TEXT,                      -- 空串 = 该条弹幕 uid 脱敏/低置信 (不进贡献榜)
    nickname      TEXT,
    token         TEXT NOT NULL,
    gift_name     TEXT,
    gift_id       INTEGER,
    diamond_count INTEGER,                   -- 单位音币 (gift_catalog)
    qty           INTEGER NOT NULL DEFAULT 1,-- 该条弹幕里口令出现次数
    PRIMARY KEY (account_id, room_id, msg_id, token)
);
CREATE INDEX IF NOT EXISTS ix_live_gift_room
    ON live_gifts(account_id, room_id, ts);
CREATE INDEX IF NOT EXISTS ix_live_gift_user
    ON live_gifts(account_id, room_id, user_id);

-- 关注主播: 开播自动录制 + 加入监控 (2026-10-28)
CREATE TABLE IF NOT EXISTS followed_anchors (
    account_id      TEXT NOT NULL,
    anchor_id       TEXT NOT NULL,
    nickname        TEXT,
    avatar          TEXT,
    web_rid         TEXT,
    room_id         TEXT,
    auto_record     INTEGER NOT NULL DEFAULT 1,
    enabled         INTEGER NOT NULL DEFAULT 1,
    live_status     INTEGER,                  -- 1=直播中 0=未开播
    last_check      REAL,
    last_live_at    REAL,
    last_error      TEXT,
    created_at      REAL NOT NULL,
    platform        TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (account_id, anchor_id)
);
CREATE INDEX IF NOT EXISTS ix_followed_anchor_status
    ON followed_anchors(account_id, enabled, live_status);

-- 主播开播场次历史：关注主播的每次开播/下播时间线 (2026-10-28)
CREATE TABLE IF NOT EXISTS anchor_live_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  TEXT NOT NULL,
    anchor_id   TEXT NOT NULL,
    nickname    TEXT,
    room_id     TEXT,
    started_at  REAL NOT NULL,
    ended_at    REAL,
    duration_s  REAL,
    recorded    INTEGER NOT NULL DEFAULT 0,
    platform    TEXT NOT NULL DEFAULT 'douyin'
);
CREATE INDEX IF NOT EXISTS ix_anchor_live_sessions
    ON anchor_live_sessions(account_id, anchor_id, started_at);

-- 录像库：只有手动加入这里的直播间才允许录像（录制白名单）
CREATE TABLE IF NOT EXISTS recording_library (
    account_id  TEXT NOT NULL,
    anchor_id   TEXT NOT NULL,
    nickname    TEXT,
    room_id     TEXT,
    web_rid     TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL,
    platform    TEXT NOT NULL DEFAULT 'douyin',
    PRIMARY KEY (account_id, anchor_id)
);
CREATE INDEX IF NOT EXISTS ix_recording_library
    ON recording_library(account_id, enabled);

-- ------------------------------------------------- 商业推广广告位 (2026-11-04)
CREATE TABLE IF NOT EXISTS ad_slots (
    slot_id     TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    subtitle    TEXT DEFAULT '',
    badge       TEXT DEFAULT '商业推广',
    image_url   TEXT DEFAULT '',
    link_url    TEXT DEFAULT '',
    button_text TEXT DEFAULT '了解详情 ↗',
    enabled     INTEGER NOT NULL DEFAULT 1,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL
);

-- ------------------------------------------------- 自营优选商品库 (2026-11-04)
CREATE TABLE IF NOT EXISTS self_products (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id     TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL,
    highlight      TEXT DEFAULT '',
    price_yuan     REAL NOT NULL DEFAULT 0.0,
    original_price REAL DEFAULT 0.0,
    sales_text     TEXT DEFAULT '',
    cover          TEXT DEFAULT '',
    images_json    TEXT DEFAULT '[]',
    shop_name      TEXT DEFAULT '自营品质选品',
    detail_url     TEXT DEFAULT '',
    tier_tag       TEXT DEFAULT '👑 站长自营',
    category       TEXT DEFAULT '数码配件',
    stock_state    TEXT DEFAULT '正常在售',
    is_pinned      INTEGER NOT NULL DEFAULT 1,
    enabled        INTEGER NOT NULL DEFAULT 1,
    sort_order     INTEGER NOT NULL DEFAULT 0,
    delivery_type  TEXT DEFAULT 'express',
    delivery_note  TEXT DEFAULT '',
    platform       TEXT DEFAULT 'Telegram私域',
    contact_tg     TEXT DEFAULT '@suimigg',
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_self_prod_cat ON self_products(category, enabled);
CREATE INDEX IF NOT EXISTS ix_self_prod_pinned ON self_products(is_pinned, sort_order);

-- ------------------------------------------------- 评论区/弹幕线索雷达 (Lead Radar)
CREATE TABLE IF NOT EXISTS lead_campaigns (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT '',
    account_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    industry TEXT NOT NULL DEFAULT 'ride_hailing',
    status TEXT NOT NULL DEFAULT 'active',
    keywords_json TEXT NOT NULL DEFAULT '[]',
    exclude_keywords_json TEXT NOT NULL DEFAULT '[]',
    source_modes_json TEXT NOT NULL DEFAULT '["video_search","live_danmaku"]',
    target_aweme_ids_json TEXT NOT NULL DEFAULT '[]',
    profile_hook TEXT NOT NULL DEFAULT '',
    reply_style TEXT NOT NULL DEFAULT 'peer_helper',
    reply_prompt TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL DEFAULT '',
    reply_mode TEXT NOT NULL DEFAULT 'ai_topic',
    script_templates_json TEXT NOT NULL DEFAULT '[]',
    city TEXT NOT NULL DEFAULT '',
    max_per_hour INTEGER NOT NULL DEFAULT 8,
    max_per_day INTEGER NOT NULL DEFAULT 30,
    max_per_video INTEGER NOT NULL DEFAULT 2,
    min_interval_s REAL NOT NULL DEFAULT 25.0,
    max_interval_s REAL NOT NULL DEFAULT 55.0,
    min_score INTEGER NOT NULL DEFAULT 20,
    dry_run INTEGER NOT NULL DEFAULT 1,
    auto_reply_enabled INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_scan_at REAL,
    last_error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    platform TEXT NOT NULL DEFAULT 'douyin'
);
CREATE INDEX IF NOT EXISTS ix_lead_camp_owner ON lead_campaigns(owner_id, account_id, enabled);
CREATE INDEX IF NOT EXISTS ix_lead_camp_acct ON lead_campaigns(account_id, updated_at);

CREATE TABLE IF NOT EXISTS lead_captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL DEFAULT '',
    account_id TEXT NOT NULL DEFAULT '',
    campaign_id TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'video_search',
    aweme_id TEXT NOT NULL DEFAULT '',
    aweme_desc TEXT DEFAULT '',
    aweme_author TEXT NOT NULL DEFAULT '',
    aweme_author_sec_uid TEXT NOT NULL DEFAULT '',
    aweme_cover TEXT NOT NULL DEFAULT '',
    aweme_create_time REAL,
    aweme_comment_count INTEGER NOT NULL DEFAULT 0,
    aweme_digg_count INTEGER NOT NULL DEFAULT 0,
    room_id TEXT DEFAULT '',
    cid TEXT NOT NULL DEFAULT '',
    comment_id TEXT NOT NULL DEFAULT '',
    root_cid TEXT DEFAULT '',
    parent_cid TEXT DEFAULT '',
    peer_uid TEXT DEFAULT '',
    peer_sec_uid TEXT DEFAULT '',
    peer_name TEXT DEFAULT '',
    peer_nickname TEXT NOT NULL DEFAULT '',
    peer_ip_label TEXT NOT NULL DEFAULT '',
    comment_text TEXT NOT NULL DEFAULT '',
    comment_digg_count INTEGER NOT NULL DEFAULT 0,
    comment_create_time REAL,
    matched_keywords_json TEXT NOT NULL DEFAULT '[]',
    intent_score INTEGER NOT NULL DEFAULT 0,
    intent_reason TEXT DEFAULT '',
    intent_tags_json TEXT NOT NULL DEFAULT '[]',
    recommended_action TEXT NOT NULL DEFAULT 'reply',
    video_relevance_score INTEGER NOT NULL DEFAULT 0,
    score INTEGER NOT NULL DEFAULT 0,
    score_reason TEXT NOT NULL DEFAULT '',
    reply_draft TEXT DEFAULT '',
    draft_reply TEXT NOT NULL DEFAULT '',
    draft_model TEXT NOT NULL DEFAULT '',
    reply_status TEXT NOT NULL DEFAULT 'new',
    like_status TEXT NOT NULL DEFAULT 'not_supported',
    reply_cid TEXT DEFAULT '',
    reply_error TEXT DEFAULT '',
    dm_inbound INTEGER NOT NULL DEFAULT 0,
    dm_conversation_id TEXT DEFAULT '',
    dm_inbound_at REAL,
    converted_at REAL,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    replied_at REAL,
    updated_at REAL NOT NULL,
    platform TEXT NOT NULL DEFAULT 'douyin',
    UNIQUE(campaign_id, comment_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_lead_cap_cid
    ON lead_captures(owner_id, account_id, source_type, aweme_id, cid)
    WHERE cid <> '';
CREATE INDEX IF NOT EXISTS ix_lead_cap_owner_status ON lead_captures(owner_id, account_id, reply_status, created_at);
CREATE INDEX IF NOT EXISTS ix_lead_cap_camp ON lead_captures(campaign_id, score DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_lead_cap_peer ON lead_captures(account_id, peer_uid, peer_sec_uid);

-- ------------------------------------------------- 司机线索库 & AI 外呼机器人 (Outbound Bot)
CREATE TABLE IF NOT EXISTS driver_leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL,
    phone_masked TEXT NOT NULL DEFAULT '',
    city TEXT DEFAULT '',
    vehicle_status TEXT DEFAULT '',
    platform TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    call_count INTEGER NOT NULL DEFAULT 0,
    last_call_at REAL,
    last_summary TEXT DEFAULT '',
    wechat_added INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(owner_id, phone)
);
CREATE INDEX IF NOT EXISTS ix_driver_leads_owner_status ON driver_leads(owner_id, status, updated_at);
CREATE INDEX IF NOT EXISTS ix_driver_leads_city ON driver_leads(owner_id, city);

CREATE TABLE IF NOT EXISTS outbound_campaigns (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    industry TEXT NOT NULL DEFAULT 'ride_hailing',
    mode TEXT NOT NULL DEFAULT 'simulator',
    opening_template TEXT NOT NULL,
    reward_policy TEXT NOT NULL DEFAULT '',
    wechat_hook TEXT NOT NULL DEFAULT '',
    persona_prompt TEXT NOT NULL DEFAULT '',
    voice_style TEXT NOT NULL DEFAULT 'warm_colleague',
    gateway_url TEXT NOT NULL DEFAULT '',
    gateway_token_enc TEXT NOT NULL DEFAULT '',
    call_window_start TEXT NOT NULL DEFAULT '09:00',
    call_window_end TEXT NOT NULL DEFAULT '20:00',
    max_concurrency INTEGER NOT NULL DEFAULT 3,
    cooldown_days INTEGER NOT NULL DEFAULT 3,
    max_turns INTEGER NOT NULL DEFAULT 8,
    status TEXT NOT NULL DEFAULT 'idle',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_outbound_camp_owner ON outbound_campaigns(owner_id, status, updated_at);

CREATE TABLE IF NOT EXISTS outbound_calls (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT '',
    campaign_id TEXT NOT NULL DEFAULT '',
    driver_id INTEGER,
    driver_name TEXT DEFAULT '',
    driver_phone_masked TEXT DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'simulator',
    call_status TEXT NOT NULL DEFAULT 'queued',
    outcome TEXT DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'opening',
    transcript_json TEXT NOT NULL DEFAULT '[]',
    summary TEXT DEFAULT '',
    turns_count INTEGER NOT NULL DEFAULT 0,
    external_call_id TEXT DEFAULT '',
    started_at REAL NOT NULL,
    ended_at REAL
);
CREATE INDEX IF NOT EXISTS ix_outbound_calls_owner ON outbound_calls(owner_id, campaign_id, started_at);
CREATE INDEX IF NOT EXISTS ix_outbound_calls_driver ON outbound_calls(owner_id, driver_id, started_at);

-- ---------------------------------------------------------------- 多租户插件治理 (每用户独立装卸启停 + 管理员全局策略)
CREATE TABLE IF NOT EXISTS user_plugins (
    user_id      TEXT NOT NULL,
    plugin_id    TEXT NOT NULL,
    installed    INTEGER NOT NULL DEFAULT 1,
    enabled      INTEGER NOT NULL DEFAULT 1,
    installed_at REAL NOT NULL DEFAULT 0,
    updated_at   REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, plugin_id)
);
CREATE INDEX IF NOT EXISTS ix_user_plugins_uid ON user_plugins(user_id, installed);

CREATE TABLE IF NOT EXISTS plugin_policies (
    plugin_id    TEXT PRIMARY KEY,
    allow_users  INTEGER NOT NULL DEFAULT 1,
    note         TEXT DEFAULT '',
    updated_by   TEXT DEFAULT '',
    updated_at   REAL NOT NULL DEFAULT 0
);

-- ---------------------------------------------------------------- 小红书创作工坊 & 协议发布历史 (按 owner_id 严格隔离)
CREATE TABLE IF NOT EXISTS xhs_ideas (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT NOT NULL,
    domain      TEXT DEFAULT '',
    style       TEXT DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    hook        TEXT DEFAULT '',
    points_json TEXT DEFAULT '[]',
    tags_json   TEXT DEFAULT '[]',
    status      TEXT NOT NULL DEFAULT 'new',
    created_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_xhs_ideas_owner_ts ON xhs_ideas(owner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS xhs_publish_history (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT NOT NULL,
    account_id  TEXT DEFAULT '',
    title       TEXT DEFAULT '',
    content     TEXT DEFAULT '',
    tags_json   TEXT DEFAULT '[]',
    images_json TEXT DEFAULT '[]',
    visibility  TEXT DEFAULT '公开可见',
    is_original INTEGER NOT NULL DEFAULT 1,
    schedule_at TEXT DEFAULT '',
    via         TEXT DEFAULT 'protocol',
    ok          INTEGER NOT NULL DEFAULT 0,
    note_id     TEXT DEFAULT '',
    share_link  TEXT DEFAULT '',
    detail      TEXT DEFAULT '',
    created_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_xhs_pub_owner_ts ON xhs_publish_history(owner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS xhs_image_services (
    id           TEXT PRIMARY KEY,
    owner_id     TEXT NOT NULL,
    name         TEXT NOT NULL DEFAULT '生图服务',
    protocol     TEXT DEFAULT '',
    base_url     TEXT DEFAULT '',
    api_key_enc  TEXT DEFAULT '',
    api_key_mask TEXT DEFAULT '',
    model        TEXT DEFAULT '',
    size         TEXT DEFAULT '',
    ref_image    TEXT DEFAULT '',
    is_default   INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL DEFAULT 0,
    updated_at   REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_xhs_imgsvc_owner ON xhs_image_services(owner_id, is_default DESC, updated_at DESC);

CREATE TABLE IF NOT EXISTS xhs_drafts (
    id                 TEXT PRIMARY KEY,
    owner_id           TEXT NOT NULL,
    title              TEXT DEFAULT '',
    content            TEXT DEFAULT '',
    tags_json          TEXT DEFAULT '[]',
    images_json        TEXT DEFAULT '[]',
    image_prompts_json TEXT DEFAULT '[]',
    visibility         TEXT DEFAULT '仅自己可见',
    is_original        INTEGER NOT NULL DEFAULT 1,
    schedule_at        TEXT DEFAULT '',
    meta_json          TEXT DEFAULT '{}',
    created_at         REAL NOT NULL DEFAULT 0,
    updated_at         REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_xhs_drafts_owner_ts ON xhs_drafts(owner_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS media_assets (
    id              TEXT PRIMARY KEY,
    owner_id        TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'image',
    title           TEXT DEFAULT '',
    tags_json       TEXT DEFAULT '[]',
    source          TEXT DEFAULT 'manual',
    source_platform TEXT DEFAULT 'global',
    file_name       TEXT NOT NULL,
    mime            TEXT NOT NULL,
    size_bytes      INTEGER NOT NULL DEFAULT 0,
    width           INTEGER NOT NULL DEFAULT 0,
    height          INTEGER NOT NULL DEFAULT 0,
    duration_s      REAL NOT NULL DEFAULT 0,
    prompt          TEXT DEFAULT '',
    meta_json       TEXT DEFAULT '{}',
    sha256          TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_media_assets_owner_ts ON media_assets(owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_media_assets_owner_kind ON media_assets(owner_id, kind, created_at DESC);

CREATE TABLE IF NOT EXISTS douyin_publish_history (
    id             TEXT PRIMARY KEY,
    owner_id       TEXT NOT NULL,
    account_id     TEXT NOT NULL DEFAULT '',
    publish_type   TEXT NOT NULL DEFAULT 'video',
    title          TEXT DEFAULT '',
    content        TEXT DEFAULT '',
    tags_json      TEXT DEFAULT '[]',
    media_ids_json TEXT DEFAULT '[]',
    visibility     TEXT DEFAULT '公开可见',
    is_daily       INTEGER NOT NULL DEFAULT 0,
    schedule_at    TEXT DEFAULT '',
    via            TEXT DEFAULT 'creator_web',
    ok             INTEGER NOT NULL DEFAULT 0,
    aweme_id       TEXT DEFAULT '',
    share_link     TEXT DEFAULT '',
    detail         TEXT DEFAULT '',
    created_at     REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_dy_pub_owner_ts ON douyin_publish_history(owner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS douyin_drafts (
    id             TEXT PRIMARY KEY,
    owner_id       TEXT NOT NULL,
    publish_type   TEXT NOT NULL DEFAULT 'video',
    title          TEXT DEFAULT '',
    content        TEXT DEFAULT '',
    tags_json      TEXT DEFAULT '[]',
    media_ids_json TEXT DEFAULT '[]',
    visibility     TEXT DEFAULT '公开可见',
    is_daily       INTEGER NOT NULL DEFAULT 0,
    schedule_at    TEXT DEFAULT '',
    meta_json      TEXT DEFAULT '{}',
    created_at     REAL NOT NULL DEFAULT 0,
    updated_at     REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_dy_drafts_owner_ts ON douyin_drafts(owner_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS ai_proxy_tasks (
    task_id          TEXT PRIMARY KEY,
    owner_id         TEXT NOT NULL,
    username         TEXT NOT NULL DEFAULT '',
    provider         TEXT NOT NULL,
    task_type        TEXT NOT NULL DEFAULT 'chat',
    endpoint         TEXT NOT NULL DEFAULT '',
    model            TEXT NOT NULL DEFAULT '',
    title            TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'running',
    http_status      INTEGER NOT NULL DEFAULT 0,
    duration_ms      INTEGER NOT NULL DEFAULT 0,
    upstream_task_id TEXT NOT NULL DEFAULT '',
    request_payload  TEXT NOT NULL DEFAULT '{}',
    response_payload TEXT NOT NULL DEFAULT '{}',
    error_detail     TEXT NOT NULL DEFAULT '',
    steps_json       TEXT NOT NULL DEFAULT '[]',
    created_at       REAL NOT NULL DEFAULT 0,
    updated_at       REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_ai_proxy_tasks_owner_ts ON ai_proxy_tasks(owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_ai_proxy_tasks_prov_ts ON ai_proxy_tasks(provider, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_ai_proxy_tasks_upstream ON ai_proxy_tasks(upstream_task_id);
"""

# 账号维度表的索引统一在迁移之后创建: 旧库的表还没有 account_id 列,
# 若在 SCHEMA 里直接建 (account_id, ...) 索引会在启动时直接报错。
ACCOUNT_INDEXES = """
CREATE INDEX IF NOT EXISTS ix_room_time
    ON room_samples(account_id, ts);
CREATE INDEX IF NOT EXISTS ix_dmk_room_ts
    ON danmaku(account_id, room_id, ts);
CREATE INDEX IF NOT EXISTS ix_dmk_user
    ON danmaku(account_id, room_id, user_id);
CREATE INDEX IF NOT EXISTS ix_gift_room_ts
    ON gift_events(account_id, room_id, ts);
CREATE INDEX IF NOT EXISTS ix_rank_room
    ON rank_snapshots(account_id, room_id, rank_type, collected_at);
-- 2026-11-05 性能: im_conversations 的 JOIN 键是 conversation_short_id,
-- 但它原先**不在任何索引里** -> 每次会话联表都全表扫 1 万行。
CREATE INDEX IF NOT EXISTS ix_im_msg_conv_short
    ON im_messages(account_id, conversation_short_id, create_time);
-- collection_tasks 按 (kind, state) 查任务列表, 原先只有主键索引。
CREATE INDEX IF NOT EXISTS ix_coll_task_kind_state
    ON collection_tasks(kind, state, updated_at);
-- room_1m 是聚合表, 查询维度是 (account_id, room_id, 时间范围)。
CREATE INDEX IF NOT EXISTS ix_room_1m_acct_room
    ON room_1m(account_id, room_id, bucket);
"""

# 账号维度迁移: 旧表按目标 DDL 重建, 保留旧列与数据, account_id 缺省填 ''。
# 不使用 PRAGMA user_version, 每次启动按实际列/PK 判断, 天然幂等。
_ACCOUNT_TABLE_DDL: Dict[str, str] = {
    "room_samples": """
CREATE TABLE {name} (
    account_id  TEXT NOT NULL DEFAULT '',
    room_id     TEXT NOT NULL,
    ts          REAL NOT NULL,
    title       TEXT,
    anchor_id   TEXT,
    anchor_name TEXT,
    status      INTEGER,
    online_user_count INTEGER,
    online_bucket     TEXT,
    stat_unlabeled_6  INTEGER,
    danmaku_total     INTEGER,
    danmaku_speech    INTEGER,
    danmaku_rate_per_min REAL,
    unique_speakers   INTEGER,
    show_cart   INTEGER,
    like_count  INTEGER,
    PRIMARY KEY (account_id, room_id, ts)
)""",
    "danmaku": """
CREATE TABLE {name} (
    account_id TEXT NOT NULL DEFAULT '',
    room_id   TEXT NOT NULL,
    msg_id    TEXT NOT NULL,
    ts        REAL NOT NULL,
    user_id   TEXT,
    nickname  TEXT,
    content   TEXT,
    is_lottery INTEGER NOT NULL DEFAULT 0,
    tokens    TEXT,
    PRIMARY KEY (account_id, room_id, msg_id)
)""",
    "gift_events": """
CREATE TABLE {name} (
    account_id  TEXT NOT NULL DEFAULT '',
    room_id     TEXT NOT NULL,
    ts          REAL NOT NULL,
    token       TEXT NOT NULL,
    gift_name   TEXT,
    gift_id     INTEGER,
    diamond_count INTEGER,
    diamond_total INTEGER,
    nickname    TEXT,
    user_id     TEXT,
    PRIMARY KEY (account_id, room_id, ts, token, user_id)
)""",
    "rank_snapshots": """
CREATE TABLE {name} (
    account_id  TEXT NOT NULL DEFAULT '',
    room_id     TEXT NOT NULL,
    rank_type   TEXT NOT NULL,
    collected_at REAL NOT NULL,
    rank_index  INTEGER,
    user_id     TEXT,
    nickname    TEXT,
    score       REAL,
    display_id  TEXT,
    sec_uid     TEXT,
    raw         TEXT,
    PRIMARY KEY (account_id, room_id, rank_type, collected_at, user_id)
)""",
    "lottery_snapshots": """
CREATE TABLE {name} (
    account_id    TEXT NOT NULL DEFAULT '',
    room_id       TEXT NOT NULL,
    lottery_id    TEXT NOT NULL,
    collected_at  REAL NOT NULL,
    status        INTEGER,
    start_time    REAL,
    draw_time     REAL,
    count_down    INTEGER,
    candidate_num INTEGER,
    my_has_command INTEGER,
    my_is_watching INTEGER,
    my_has_follow   INTEGER,
    my_has_gift     INTEGER,
    raw           TEXT,
    PRIMARY KEY (account_id, room_id, lottery_id, collected_at)
)""",
    "room_1m": """
CREATE TABLE {name} (
    account_id TEXT NOT NULL DEFAULT '',
    room_id  TEXT NOT NULL,
    bucket   INTEGER NOT NULL,
    online_avg REAL, online_max INTEGER, online_min INTEGER,
    online_samples INTEGER,
    danmaku_total INTEGER, danmaku_speech INTEGER, unique_speakers INTEGER,
    gift_diamond_total INTEGER,
    PRIMARY KEY (account_id, room_id, bucket)
)""",
    "cursors": """
CREATE TABLE {name} (
    account_id  TEXT NOT NULL DEFAULT '',
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    updated_at  REAL NOT NULL,
    PRIMARY KEY (account_id, key)
)""",
}

_ACCOUNT_TABLE_PK: Dict[str, tuple] = {
    "room_samples": ("account_id", "room_id", "ts"),
    "danmaku": ("account_id", "room_id", "msg_id"),
    "gift_events": ("account_id", "room_id", "ts", "token", "user_id"),
    "rank_snapshots": ("account_id", "room_id", "rank_type",
                       "collected_at", "user_id"),
    "lottery_snapshots": ("account_id", "room_id", "lottery_id",
                          "collected_at"),
    "room_1m": ("account_id", "room_id", "bucket"),
    "cursors": ("account_id", "key"),
}

_ACCOUNT_INDEX_NAMES = ("ix_room_time", "ix_dmk_room_ts", "ix_dmk_user",
                        "ix_gift_room_ts", "ix_rank_room")

# 多平台维度迁移: 17 张多平台业务表按 PRAGMA table_info 幂等补齐 platform 列 (默认 'douyin')
_PLATFORM_MIGRATE_TABLES: Tuple[str, ...] = (
    "cursors",
    "collection_tasks",
    "user_profiles",
    "library_items",
    "user_batch_tasks",
    "user_batch_results",
    "my_content",
    "ai_reports",
    "im_conversations",
    "im_messages",
    "im_auto_replies",
    "im_reply_log",
    "followed_anchors",
    "anchor_live_sessions",
    "recording_library",
    "lead_campaigns",
    "lead_captures",
)

# 高频按 platform 过滤查询的 5 张核心表补轻量化索引
_PLATFORM_INDEX_TABLES: Tuple[str, ...] = (
    "library_items",
    "ai_reports",
    "user_batch_tasks",
    "lead_campaigns",
    "im_conversations",
)

# 批量提交阈值
BATCH_SIZE = 200
BATCH_LINGER = 1.0  # 秒
_FLUSH = "__FLUSH__"

# ---------------------------------------------------------------- 多租户隔离
#
# 隔离在**数据层**收口: 上层 (api.py) 每个请求设置一次租户上下文, 之后所有
# store.query()/query_one() 自动带上账号 / 属主过滤, 租户读不到别人的行。
#
# 过滤条件**下推到表本身** (FROM 表 → FROM (SELECT * FROM t WHERE ...) t),
# 而不是把整条语句包一层 —— 包一层会让 ORDER BY / GROUP BY / LIMIT 先于
# 过滤生效 (LIMIT 截断的是未过滤的行), 结果既不完整也不安全。
#
# 判定"这张表要不要过滤"靠 PRAGMA table_info 的列集合 (进程内缓存):
#   * 有 owner_id 列  → 按属主过滤 (PII 表, 旧行 owner_id 为 NULL → 不可见);
#   * 有 account_id 列 → 按本租户的账号列表过滤;
#   * 两者都没有 / 命中系统表豁免 → 不过滤。

# 系统 / 共享表: 永远不做租户过滤 (全局配置、审计、目录、租户注册表)。
_TENANT_EXEMPT_TABLES = frozenset({
    "settings", "plugins", "users", "audit_logs", "ad_slots",
    "self_products", "accounts", "sqlite_sequence", "sqlite_master",
    "sqlite_temp_master",
})


@dataclass(frozen=True)
class TenantScope:
    """当前上下文的租户身份。

    ``account_ids`` 为空表示"该租户名下没有任何账号" —— 此时读带
    ``account_id`` 的表必须返回空集, 而不是退化成全量。
    """

    account_ids: Tuple[str, ...] = ()
    owner_id: Optional[str] = None
    is_admin: bool = False


# 租户作用域存储: ContextVar 而不是 Store 实例属性 (2026-11-06 审计 P0-2)。
# Store 是进程级单例, 实例属性会让并发请求互踩: A 请求在 await 点挂起期间,
# B 请求 set 的新 scope 会被 A 恢复后的 query() 读到 → 跨租户串数据。
# ContextVar 按 asyncio context 隔离, 每个 HTTP 请求 (每个 task) 各持一份;
# 同步后台线程 (写入队列/维护循环) 各自的 context 从未 set → 拿到哨兵。
# 哨兵语义: 显式区分「从未设置」与「设置过又清除」—— 两者对外都表现为
# None scope (全量放行旧语义), 但分开存便于将来给后台任务绑定专门的
# 系统 scope 做 fail-closed 迁移时, 不至于和"没初始化"混淆。
_NO_SCOPE: Any = object()
_tenant_scope_var: "contextvars.ContextVar[Any]" = contextvars.ContextVar(
    "store_tenant_scope", default=_NO_SCOPE)


_SQL_TOKEN_RE = re.compile(
    r"(?P<ws>\s+)"
    r"|(?P<line_comment>--[^\n]*)"
    r"|(?P<block_comment>/\*.*?\*/)"
    r"|(?P<string>'(?:[^']|'')*')"
    r"|(?P<qident>\"(?:[^\"]|\"\")*\"|`(?:[^`]|``)*`|\[[^\]]*\])"
    r"|(?P<param>\?\d*)"
    r"|(?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"|(?P<ident>[A-Za-z_][A-Za-z_0-9_$]*)"
    r"|(?P<op><=|>=|<>|!=|\|\||[-+*/%<>=(),.;~&|])"
    r"|(?P<other>.)",
    re.S,
)

# FROM / JOIN 之后可能出现的关键字 —— 它们不是表别名。
_SQL_FROM_STOP_WORDS = frozenset({
    "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "OFFSET", "JOIN", "INNER",
    "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "ON", "USING", "UNION",
    "INTERSECT", "EXCEPT", "SELECT", "VALUES", "SET", "RETURNING", "WINDOW",
    "PARTITION", "AND", "OR", "NOT", "IS", "IN", "LIKE", "GLOB", "BETWEEN",
    "CASE", "WHEN", "THEN", "ELSE", "END", "AS", "INDEXED", "BY", "NULL",
    "DISTINCT", "ALL", "ANY", "EXISTS", "ASC", "DESC", "COLLATE", "ESCAPE",
    "WITH", "RECURSIVE", "FILTER", "OVER", "DEFAULT", "PRIMARY", "KEY",
    "UNIQUE", "CHECK", "REFERENCES", "CONSTRAINT", "FOREIGN", "DO", "NOTHING",
    "EXCLUDE", "NO", "ACTION", "MATCH", "REGEXP", "NULLS", "FIRST", "LAST",
    "ROW", "ROWS", "RANGE", "GROUPS", "PRECEDING", "FOLLOWING", "UNBOUNDED",
    "CURRENT", "RETURN",
})


def _sql_tokens(sql: str) -> List[Tuple[str, str, int, int]]:
    """把 SQL 切成 (kind, text, start, end); 注释/空白保留但单独标记。"""
    out: List[Tuple[str, str, int, int]] = []
    for m in _SQL_TOKEN_RE.finditer(sql):
        kind = m.lastgroup or "other"
        out.append((kind, m.group(), m.start(), m.end()))
    return out


def _unquote_ident(text: str) -> str:
    """去掉标识符外层引号: "x" / `x` / [x] → x。"""
    if len(text) >= 2:
        if text[0] == '"' and text[-1] == '"':
            return text[1:-1].replace('""', '"')
        if text[0] == "`" and text[-1] == "`":
            return text[1:-1].replace("``", "`")
        if text[0] == "[" and text[-1] == "]":
            return text[1:-1]
    return text


def _quote_alias(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name or ""):
        return name
    return '"%s"' % (name or "").replace('"', '""')


_SQL_TRIVIA = ("ws", "line_comment", "block_comment")


def _find_table_refs(
    toks: List[Tuple[str, str, int, int]],
) -> List[Tuple[int, int, str, str, bool, str, str]]:
    """找出所有 FROM/JOIN 后的表引用 (支持括号表引用、子查询/TVF 后逗号列表、schema 点空白/注释)。

    返回列表元素: (start_i, end_i, raw, plain, has_alias, schema_prefix, alias_text)。
    """
    n = len(toks)
    refs: List[Tuple[int, int, str, str, bool, str, str]] = []
    seen_starts: set = set()

    def _skip_trivia(idx: int, limit: int) -> int:
        while idx < limit and toks[idx][0] in _SQL_TRIVIA:
            idx += 1
        return idx

    def _find_matching_paren(open_i: int, limit: int) -> int:
        depth = 0
        k = open_i
        while k < limit:
            if toks[k][0] == "op":
                if toks[k][1] == "(":
                    depth += 1
                elif toks[k][1] == ")":
                    depth -= 1
                    if depth == 0:
                        return k
            k += 1
        return limit

    def _skip_alias(idx: int, limit: int) -> Tuple[int, bool, str]:
        k = _skip_trivia(idx, limit)
        if k < limit and toks[k][0] == "ident" and toks[k][1].upper() == "AS":
            m = _skip_trivia(k + 1, limit)
            if m < limit and toks[m][0] in ("ident", "qident"):
                return m + 1, True, toks[m][1]
        elif (k < limit and toks[k][0] in ("ident", "qident")
              and toks[k][1].upper() not in _SQL_FROM_STOP_WORDS):
            return k + 1, True, toks[k][1]
        return idx, False, ""

    def _skip_indexed_by(idx: int, limit: int) -> int:
        k = _skip_trivia(idx, limit)
        if k < limit and toks[k][0] == "ident":
            kw = toks[k][1].upper()
            if kw == "INDEXED":
                m = _skip_trivia(k + 1, limit)
                if m < limit and toks[m][0] == "ident" and toks[m][1].upper() == "BY":
                    idx_i = _skip_trivia(m + 1, limit)
                    if idx_i < limit and toks[idx_i][0] in ("ident", "qident"):
                        return idx_i + 1
            elif kw == "NOT":
                m = _skip_trivia(k + 1, limit)
                if m < limit and toks[m][0] == "ident" and toks[m][1].upper() == "INDEXED":
                    return m + 1
        return idx

    def _try_single_paren_table(
        open_i: int, close_i: int
    ) -> Optional[Tuple[str, str, str, bool]]:
        """若括号内严格只有单个表引用 (可多层嵌套括号及别名), 返回 (raw, schema_prefix, alias, has_alias)。"""
        inner = _skip_trivia(open_i + 1, close_i)
        if inner >= close_i:
            return None
        if toks[inner][0] == "op" and toks[inner][1] == "(":
            inner_close = _find_matching_paren(inner, close_i)
            if inner_close >= close_i:
                return None
            sub = _try_single_paren_table(inner, inner_close)
            if sub is None:
                return None
            after_i, has_a, a_txt = _skip_alias(inner_close + 1, close_i)
            after_i = _skip_indexed_by(after_i, close_i)
            if _skip_trivia(after_i, close_i) != close_i:
                return None
            raw, schema_prefix, inner_alias, inner_has = sub
            return raw, schema_prefix, a_txt or inner_alias, has_a or inner_has
        if toks[inner][0] not in ("ident", "qident"):
            return None
        if toks[inner][0] == "ident" and toks[inner][1].upper() in (
            "SELECT", "WITH", "VALUES"
        ):
            return None
        raw = toks[inner][1]
        schema_prefix = ""
        cur_end = inner + 1
        dot_i = _skip_trivia(cur_end, close_i)
        if dot_i < close_i and toks[dot_i][0] == "op" and toks[dot_i][1] == ".":
            tbl_i = _skip_trivia(dot_i + 1, close_i)
            if tbl_i < close_i and toks[tbl_i][0] in ("ident", "qident"):
                schema_prefix = toks[inner][1] + "."
                raw = toks[tbl_i][1]
                cur_end = tbl_i + 1
            else:
                return None
        # 括号内若是表值函数 (如 (json_each('[1]'))) 不是普通表
        after_name = _skip_trivia(cur_end, close_i)
        if after_name < close_i and toks[after_name][0] == "op" and toks[after_name][1] == "(":
            return None
        after_alias, has_a, a_txt = _skip_alias(cur_end, close_i)
        after_idx = _skip_indexed_by(after_alias, close_i)
        if _skip_trivia(after_idx, close_i) != close_i:
            return None
        return raw, schema_prefix, a_txt, has_a

    def _scan_table_list(j: int, limit: int) -> None:
        while j < limit:
            j = _skip_trivia(j, limit)
            if j >= limit:
                break
            kind, text = toks[j][0], toks[j][1]
            # 1) 括号项: 子查询 (SELECT ...), 括号包裹单表 (danmaku), 或括号包裹 join/逗号表列表
            if kind == "op" and text == "(":
                close_i = _find_matching_paren(j, limit)
                if close_i >= limit:
                    break
                inner = _skip_trivia(j + 1, close_i)
                is_subquery = (
                    inner < close_i
                    and toks[inner][0] == "ident"
                    and toks[inner][1].upper() in ("SELECT", "WITH", "VALUES")
                )
                if is_subquery:
                    # 派生表内层 SELECT 由外层循环独立扫到; 跳过整个 (...) 及可选别名后继续逗号列表
                    end_i, _ha, _at = _skip_alias(close_i + 1, limit)
                else:
                    single = _try_single_paren_table(j, close_i)
                    if single is not None:
                        raw, schema_prefix, inner_alias, inner_has = single
                        end_i, outer_has, outer_alias = _skip_alias(close_i + 1, limit)
                        end_i = _skip_indexed_by(end_i, limit)
                        if j not in seen_starts:
                            seen_starts.add(j)
                            refs.append((
                                j, end_i, raw, _unquote_ident(raw),
                                outer_has or inner_has, schema_prefix,
                                outer_alias or inner_alias,
                            ))
                    else:
                        # 括号包裹的复合表列表或 JOIN: 递归扫描内层, 再继续外层逗号列表
                        _scan_table_list(j + 1, close_i)
                        end_i, _ha, _at = _skip_alias(close_i + 1, limit)
                nxt = _skip_trivia(end_i, limit)
                if nxt < limit and toks[nxt][0] == "op" and toks[nxt][1] == ",":
                    j = nxt + 1
                    continue
                break

            # 2) 普通表名 / schema.表名 / 表值函数 (json_each(...))
            if kind in ("ident", "qident"):
                if kind == "ident" and text.upper() in _SQL_FROM_STOP_WORDS:
                    break
                start_i = j
                end_i = j + 1
                raw = text
                schema_prefix = ""
                # schema 限定名 main . tbl (允许点号前后出现空白与注释), start_i 保持在 main 处
                dot_i = _skip_trivia(end_i, limit)
                if dot_i < limit and toks[dot_i][0] == "op" and toks[dot_i][1] == ".":
                    tbl_i = _skip_trivia(dot_i + 1, limit)
                    if tbl_i < limit and toks[tbl_i][0] in ("ident", "qident"):
                        schema_prefix = text + "."
                        raw = toks[tbl_i][1]
                        end_i = tbl_i + 1
                # 表值函数 (json_each(...), main.json_each(...)): 跳过平衡括号及别名后继续逗号列表
                after_name = _skip_trivia(end_i, limit)
                if after_name < limit and toks[after_name][0] == "op" and toks[after_name][1] == "(":
                    close_i = _find_matching_paren(after_name, limit)
                    if close_i >= limit:
                        break
                    end_i, _ha, _at = _skip_alias(close_i + 1, limit)
                else:
                    end_i, has_alias, alias_text = _skip_alias(end_i, limit)
                    end_i = _skip_indexed_by(end_i, limit)
                    if start_i not in seen_starts:
                        seen_starts.add(start_i)
                        refs.append((
                            start_i, end_i, raw, _unquote_ident(raw),
                            has_alias, schema_prefix, alias_text,
                        ))
                nxt = _skip_trivia(end_i, limit)
                if nxt < limit and toks[nxt][0] == "op" and toks[nxt][1] == ",":
                    j = nxt + 1
                    continue
                break

            break

    i = 0
    while i < n:
        kind, text, _s, _e = toks[i]
        if kind == "ident" and text.upper() in ("FROM", "JOIN"):
            _scan_table_list(i + 1, n)
        i += 1

    return refs


def _extract_referenced_tables(sql: str) -> Tuple[FrozenSet[str], FrozenSet[str]]:
    """静态提取 SQL 中 FROM/JOIN 引用的表名与 WITH 定义的 CTE 名 (均小写)。"""
    toks = _sql_tokens(sql or "")
    if not toks:
        return frozenset(), frozenset()
    refs = _find_table_refs(toks)
    tables = frozenset(plain.lower() for _s, _e, _r, plain, _ha, _sp, _at in refs if plain)

    # 提取 WITH [RECURSIVE] cte_name [(cols)] AS (...) 中的 CTE 名称
    ctes: set = set()
    n = len(toks)

    def _skip(idx: int) -> int:
        while idx < n and toks[idx][0] in _SQL_TRIVIA:
            idx += 1
        return idx

    def _match_p(open_i: int) -> int:
        depth = 0
        k = open_i
        while k < n:
            if toks[k][0] == "op":
                if toks[k][1] == "(":
                    depth += 1
                elif toks[k][1] == ")":
                    depth -= 1
                    if depth == 0:
                        return k
            k += 1
        return n

    i = 0
    while i < n:
        if toks[i][0] == "ident" and toks[i][1].upper() == "WITH":
            j = _skip(i + 1)
            if j < n and toks[j][0] == "ident" and toks[j][1].upper() == "RECURSIVE":
                j = _skip(j + 1)
            while j < n and toks[j][0] in ("ident", "qident"):
                cname = _unquote_ident(toks[j][1]).lower()
                k = _skip(j + 1)
                if k < n and toks[k][0] == "op" and toks[k][1] == "(":
                    k = _skip(_match_p(k) + 1)
                if k < n and toks[k][0] == "ident" and toks[k][1].upper() == "AS":
                    ctes.add(cname)
                    m = _skip(k + 1)
                    if m < n and toks[m][0] == "ident" and toks[m][1].upper() in ("NOT", "MATERIALIZED"):
                        if toks[m][1].upper() == "NOT":
                            m = _skip(m + 1)
                        if m < n and toks[m][0] == "ident" and toks[m][1].upper() == "MATERIALIZED":
                            m = _skip(m + 1)
                    if m < n and toks[m][0] == "op" and toks[m][1] == "(":
                        after = _skip(_match_p(m) + 1)
                        if after < n and toks[after][0] == "op" and toks[after][1] == ",":
                            j = _skip(after + 1)
                            continue
                break
        i += 1

    return tables, frozenset(ctes)


def _rewrite_tenant_sql(sql: str, args: Sequence[Any], scope: TenantScope,
                        cols_of) -> Tuple[str, Tuple[Any, ...]]:
    """把租户过滤下推到 FROM/JOIN 的表上, 返回 (新 SQL, 新参数)。

    ``cols_of(table)`` 返回该表的列集合 (小写), 未知表返回空集合。

    实现要点:
      * 只改写只读语句 (SELECT / WITH), PRAGMA / 写语句原样放行;
      * 表引用出现在 FROM / JOIN 之后; 派生表 ``(SELECT ...) x`` 里的内层
        SELECT 会各自被独立扫到, 所以嵌套子查询同样受控;
      * 原有占位符按 SQLite 的编号规则重新写成显式 ``?N``, 新注入的过滤
        参数从 max(N)+1 开始 —— 这样无论注入点在原文的哪个位置, 参数绑定
        顺序都不会错位;
      * 表名/别名一律参数化或原样引用, 不把值拼进 SQL 字符串。
    """
    toks = _sql_tokens(sql)
    if not toks:
        return sql, tuple(args)

    first = next((t for t in toks if t[0] not in _SQL_TRIVIA), None)
    if first is None or first[1].upper() not in ("SELECT", "WITH"):
        return sql, tuple(args)

    # 管理员看全量 —— 不做任何过滤
    if scope.is_admin:
        return sql, tuple(args)

    # --- 1) 原占位符的 SQLite 编号 (匿名 ? 取当前最大编号 +1) ---
    param_idx: Dict[int, int] = {}
    next_auto = 1
    max_idx = 0
    for i, (kind, text, _s, _e) in enumerate(toks):
        if kind != "param":
            continue
        if text == "?":
            idx = next_auto
            next_auto += 1
        else:
            idx = int(text[1:])
            next_auto = max(next_auto, idx + 1)
        param_idx[i] = idx
        max_idx = max(max_idx, idx)

    # --- 2) 找 FROM / JOIN 后的表引用 ---
    refs = _find_table_refs(toks)

    # --- 3) 逐表决定过滤条件 ---
    edits: List[Tuple[int, int, str]] = []
    injected: List[Tuple[int, Any]] = []
    next_idx = max_idx + 1
    for start_i, end_i, raw, plain, has_alias, schema_prefix, alias_text in refs:
        cols = cols_of(plain)
        if not cols:
            continue
        preds: List[str] = []
        if "owner_id" in cols:
            # ⚠ 必须用**显式编号** ?N, 不能用匿名 ? ——
            # SQLite 给匿名 ? 分配的是"当前最大显式索引 +1"。原 SQL 里的
            # ?N 在文本上可能排在注入点**之后**, 于是匿名 ? 会抢到同一个
            # 索引 → "Incorrect number of bindings supplied"。
            preds.append("owner_id = ?%d" % next_idx)
            injected.append((next_idx, scope.owner_id))
            next_idx += 1
        if "account_id" in cols and plain.lower() not in _TENANT_EXEMPT_TABLES:
            if scope.account_ids:
                marks = []
                for aid in scope.account_ids:
                    marks.append("?%d" % next_idx)
                    injected.append((next_idx, aid))
                    next_idx += 1
                preds.append("account_id IN (%s)" % ",".join(marks))
            else:
                # 租户名下没有账号: 必须返回空集, 而不是全量
                preds.append("account_id IN (?%d)" % next_idx)
                injected.append((next_idx, None))
                next_idx += 1
        if not preds:
            continue
        derived = "(SELECT * FROM %s%s WHERE %s)" % (schema_prefix, raw,
                                                 " AND ".join(preds))
        # ⚠ 派生表只能带**一个**别名。原 SQL 的别名 token (end_i 已含它)
        # 会被整个替换掉, 所以这里必须把别名写进派生表 —— 写成
        # "AS tbl s" 是重复别名, SQLite 直接语法错误。
        effective_alias = _unquote_ident(alias_text) if alias_text else plain
        derived += " AS %s" % _quote_alias(effective_alias)
        edits.append((toks[start_i][2], toks[end_i - 1][3], derived))

    if not edits:
        return sql, tuple(args)

    # --- 4) 原占位符改写成显式编号 ---
    for i, idx in param_idx.items():
        if toks[i][1] == "?":
            edits.append((toks[i][2], toks[i][3], "?%d" % idx))

    # --- 5) 拼回 SQL 与参数 ---
    edits.sort(key=lambda e: e[0])
    parts: List[str] = []
    cursor = 0
    for start, end, text in edits:
        if start < cursor:      # 理论不会发生; 防御性跳过
            continue
        parts.append(sql[cursor:start])
        parts.append(text)
        cursor = end
    parts.append(sql[cursor:])
    new_sql = "".join(parts)

    injected.sort(key=lambda x: x[0])
    new_args = tuple(args) + tuple(v for _i, v in injected)
    return new_sql, new_args


class Store:
    """SQLite 持久化层 (async 接口, 单写协程)。"""

    def __init__(self, path: Optional[str] = None):
        self.path = path or os.environ.get(
            "DY_CONSOLE_DB",
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "console", "data", "console.db"))
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # 租户隔离: 请求级上下文已迁到模块级 ContextVar (_tenant_scope_var,
        # 按 asyncio context 隔离, 并发请求互不覆盖 —— 见其定义处说明);
        # 实例上只剩表列缓存 (进程内, 读写都在 self._lock 保护下, 无并发问题)。
        self._cols_cache: Dict[str, FrozenSet[str]] = {}
        self._conn.executescript(SCHEMA)
        self._migrate_account_dimension()
        self._migrate_library_owner_unique()
        self._conn.executescript(ACCOUNT_INDEXES)
        # 轻量迁移: 老库补列 (列已存在则忽略)
        for _sql in (
            "ALTER TABLE llm_probe_log ADD COLUMN step TEXT",
            # 2026-10-18: 累计点赞 (只有 /webcast/room/enter/ 下发)
            "ALTER TABLE room_samples ADD COLUMN like_count INTEGER",
            # 2026-10-19: 会话对方昵称/头像（由 peer_sec_uid 反查后回填）
            "ALTER TABLE im_conversations ADD COLUMN nickname TEXT",
            "ALTER TABLE im_conversations ADD COLUMN avatar TEXT",
            "ALTER TABLE im_conversations ADD COLUMN profile_at REAL",
            # 2026-10-21: 服务端会话设置 (#51 ConversationSettingInfo) + 本地置顶
            "ALTER TABLE im_conversations ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE im_conversations ADD COLUMN pinned_at REAL",
            "ALTER TABLE im_conversations ADD COLUMN muted INTEGER",
            "ALTER TABLE im_conversations ADD COLUMN favorite INTEGER",
            # 2026-10-21: 消息完整内容 JSON (旧版在 _norm_msg 抽平面文本时,
            # 图片/表情/卡片的 URL 结构被丢弃, UI 显示不出图 —— 补存原始
            # content 解码产物; 旧数据该列为 NULL, 解析时诚实降级)
            "ALTER TABLE im_messages ADD COLUMN content_obj TEXT",
            "ALTER TABLE event_log ADD COLUMN account_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE self_products ADD COLUMN delivery_type TEXT DEFAULT 'express'",
            "ALTER TABLE self_products ADD COLUMN delivery_note TEXT DEFAULT ''",
            "ALTER TABLE self_products ADD COLUMN platform TEXT DEFAULT 'Telegram私域'",
            "ALTER TABLE self_products ADD COLUMN contact_tg TEXT DEFAULT '@suimigg'",
            # 2026-11-05: 多租户隔离 —— 5 张不含 account_id 的用户数据表补
            # owner_id 列。旧行该列为 NULL, 读取时按"不可见"处理但不删除。
            "ALTER TABLE library_items ADD COLUMN owner_id TEXT",
            "ALTER TABLE aweme_stats ADD COLUMN owner_id TEXT",
            "ALTER TABLE user_profiles ADD COLUMN owner_id TEXT",
            "ALTER TABLE user_batch_results ADD COLUMN owner_id TEXT",
            "ALTER TABLE ai_chat_messages ADD COLUMN owner_id TEXT",
            # Lead Radar 兼容补列 (同时满足 store.SCHEMA 与 LeadRadarService)
            "ALTER TABLE lead_campaigns ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
            "ALTER TABLE lead_campaigns ADD COLUMN reply_prompt TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN city TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN min_score INTEGER NOT NULL DEFAULT 20",
            "ALTER TABLE lead_campaigns ADD COLUMN last_error TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN auto_reply_enabled INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_campaigns ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE lead_campaigns ADD COLUMN topic TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_campaigns ADD COLUMN reply_mode TEXT NOT NULL DEFAULT 'ai_topic'",
            "ALTER TABLE lead_campaigns ADD COLUMN script_templates_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_captures ADD COLUMN aweme_author TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN comment_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN peer_nickname TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN score_reason TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN draft_reply TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN draft_model TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN dm_inbound INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN dm_inbound_at REAL",
            "ALTER TABLE lead_captures ADD COLUMN converted_at REAL",
            "ALTER TABLE lead_captures ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN cid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN peer_name TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN intent_score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN intent_reason TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN reply_draft TEXT DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN like_status TEXT NOT NULL DEFAULT 'not_supported'",
            "ALTER TABLE lead_captures ADD COLUMN aweme_author_sec_uid TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN aweme_cover TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN aweme_create_time REAL",
            "ALTER TABLE lead_captures ADD COLUMN aweme_comment_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN aweme_digg_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN peer_ip_label TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE lead_captures ADD COLUMN comment_digg_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE lead_captures ADD COLUMN comment_create_time REAL",
            "ALTER TABLE lead_captures ADD COLUMN intent_tags_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE lead_captures ADD COLUMN recommended_action TEXT NOT NULL DEFAULT 'reply'",
            "ALTER TABLE lead_captures ADD COLUMN video_relevance_score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE media_assets ADD COLUMN sha256 TEXT NOT NULL DEFAULT ''",
        ):
            try:
                self._conn.execute(_sql)
                self._conn.commit()
            except sqlite3.OperationalError:
                pass
        for _idx_sql in (
            "CREATE INDEX IF NOT EXISTS ix_evt_account ON event_log(account_id, ts)",
            "CREATE INDEX IF NOT EXISTS ix_media_assets_owner_sha256 ON media_assets(owner_id, sha256)",
        ):
            try:
                self._conn.execute(_idx_sql)
                self._conn.commit()
            except sqlite3.OperationalError:
                pass
        self._migrate_platform_dimension()
        self._conn.commit()
        # 旧版 collector 把表情当礼物写入 gift_name=NULL 的脏行；没有名字的行
        # 无法参与礼物榜/音币统计，启动时清掉（collector 已修，不再产生）。
        try:
            self._conn.execute("DELETE FROM gift_events WHERE gift_name IS NULL")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass
        self._scan_legacy_accounts()
        self._seed_default_ads_and_products()
        # SEC-23: 设置队列容量上限 10000，提供自然异步背压，防止 OOM
        self._q: "asyncio.Queue[Optional[tuple]]" = asyncio.Queue(maxsize=10000)
        self._submit_lock = asyncio.Lock()
        self._writer: Optional[asyncio.Task] = None
        self._closed = False
        self._accepting = True
        self._buf: List[tuple] = []
        self.stats = {"writes": 0, "batches": 0, "errors": 0}
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------ 明文通道自检
    def _scan_legacy_accounts(self) -> None:
        """启动断言：DEPRECATED 的 accounts 表若有历史行，只记列名与行数。

        ``cookies`` / ``sign_material`` 为明文敏感列；审计 payload 绝不携带
        任何值，也不携带行本身，只用 ``rows_ref="count-only"`` 标记口径。
        """
        try:
            row = self._conn.execute(
                'SELECT COUNT(*) AS c FROM "accounts"').fetchone()
            count = int(row["c"]) if row is not None else 0
        except (sqlite3.OperationalError, TypeError, ValueError):
            return
        if count <= 0:
            return
        log.warning("DEPRECATED accounts 表存在 %d 行历史明文数据；"
                    "已禁用读写，请勿再新增", count)
        payload = json.dumps(
            {"table": "accounts", "rows_ref": "count-only", "rows": count,
             "columns": list(_LEGACY_ACCOUNT_SECRET_COLUMNS)},
            ensure_ascii=False)
        # 此刻 writer_loop 尚未启动，单连接直接写 event_log 是安全的。
        try:
            self._conn.execute(
                "INSERT INTO event_log(ts,topic,room_id,payload,source,account_id)"
                " VALUES(?,?,?,?,?,?)",
                (time.time(), "secret.scan", None, payload, "store", ""))
            self._conn.commit()
        except sqlite3.OperationalError as exc:
            log.warning("secret.scan 审计写入失败: %s", exc)

    # ------------------------------------------------------------ 账号维度迁移
    def _migrate_library_owner_unique(self) -> None:
        """把 library_items 重建为 (owner_id, kind, item_id) 联合唯一。

        为什么需要重建: 旧库的 UNIQUE(kind, item_id) 是**全局**唯一 ——
        两个租户存同一个 aweme_id 会互相覆盖 (后写的顶掉先写的)。
        CREATE TABLE IF NOT EXISTS 对已存在的表不生效, ALTER TABLE 也改不了
        UNIQUE 约束, 所以只能按 SQLite 官方推荐的
        "新表 + INSERT SELECT + DROP + RENAME" 重建。

        旧行 owner_id 为 NULL —— 保留数据, 但 NULL 行对所有租户都不可见
        (读取按 owner_id = ? 精确匹配), 需要的话由运维手工回填。

        幂等: 每次启动检查实际索引, 已重建过就跳过。
        """
        with self._lock:
            cur = self._conn.cursor()
            try:
                row = cur.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' "
                    "AND name='library_items'").fetchone()
                if not row or not row[0]:
                    return
                if "UNIQUE(owner_id, kind, item_id)" in row[0].replace("  ", " "):
                    return                      # 已重建
                cols = [r[1] for r in cur.execute(
                    "PRAGMA table_info(library_items)").fetchall()]
                if "owner_id" not in cols:
                    return                      # owner_id 列都还没加, 下一轮再来
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    has_platform = "platform" in cols
                    cur.execute("DROP TABLE IF EXISTS _mig_library_items")
                    cur.execute(
                        "CREATE TABLE _mig_library_items ("
                        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                        " kind TEXT NOT NULL,"
                        " item_id TEXT NOT NULL,"
                        " title TEXT,"
                        " payload TEXT NOT NULL,"
                        " source TEXT,"
                        " created_at REAL NOT NULL,"
                        " updated_at REAL NOT NULL,"
                        " owner_id TEXT,"
                        " platform TEXT NOT NULL DEFAULT 'douyin',"
                        " UNIQUE(owner_id, kind, item_id))")
                    allowed = (
                        "id", "kind", "item_id", "title", "payload", "source",
                        "created_at", "updated_at", "owner_id",
                    ) + (("platform",) if has_platform else ())
                    common = [c for c in cols if c in allowed]
                    quoted = ", ".join(
                        '"%s"' % c.replace('"', '""') for c in common)
                    cur.execute(
                        "INSERT INTO _mig_library_items (%s) SELECT %s "
                        "FROM library_items" % (quoted, quoted))
                    cur.execute("DROP TABLE library_items")
                    cur.execute(
                        "ALTER TABLE _mig_library_items "
                        "RENAME TO library_items")
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS ix_library_kind "
                        "ON library_items(kind, updated_at)")
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS ix_library_title "
                        "ON library_items(title)")
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
            finally:
                cur.close()

    def _migrate_account_dimension(self) -> None:
        """把旧库 7 张时序/游标表重建为 (account_id, ...) 复合主键。

        采用 SQLite 官方推荐的 "新表 + INSERT SELECT + DROP + RENAME",
        保留旧表全部列与数据; 旧行 account_id 填 ''。每次启动按实际列与
        PK 顺序判断, 不使用 PRAGMA user_version, 可重复执行。
        """
        with self._lock:
            cur = self._conn.cursor()
            plans: List[tuple] = []
            stale_indexes: List[str] = []
            try:
                existing = {r[0] for r in cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()}
                for table, ddl in _ACCOUNT_TABLE_DDL.items():
                    if table not in existing:
                        continue
                    info = cur.execute(
                        "PRAGMA table_info(%s)" % table).fetchall()
                    cols = [r[1] for r in info]
                    pk = tuple(r[1] for r in sorted(
                        (r for r in info if r[5]), key=lambda r: r[5]))
                    if "account_id" in cols and pk == _ACCOUNT_TABLE_PK[table]:
                        continue
                    plans.append((table, cols))
                for name in _ACCOUNT_INDEX_NAMES:
                    row = cur.execute(
                        "SELECT sql FROM sqlite_master "
                        "WHERE type='index' AND name=?", (name,)).fetchone()
                    if row and row[0] and "account_id" not in row[0]:
                        stale_indexes.append(name)
                if not plans and not stale_indexes:
                    return
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    for table, old_cols in plans:
                        tmp = "_mig_%s" % table
                        cur.execute("DROP TABLE IF EXISTS %s" % tmp)
                        cur.execute(_ACCOUNT_TABLE_DDL[table].format(name=tmp))
                        new_cols = [r[1] for r in cur.execute(
                            "PRAGMA table_info(%s)" % tmp).fetchall()]
                        common = [c for c in old_cols if c in new_cols]
                        quoted = ", ".join(
                            '"%s"' % c.replace('"', '""') for c in common)
                        if "account_id" in new_cols and \
                                "account_id" not in old_cols:
                            ins = ('"account_id", ' + quoted
                                   if quoted else '"account_id"')
                            sel = ("'', " + quoted if quoted else "''")
                        else:
                            ins, sel = quoted, quoted
                        cur.execute(
                            "INSERT INTO %s (%s) SELECT %s FROM %s"
                            % (tmp, ins, sel, table))
                        cur.execute("DROP TABLE %s" % table)
                        cur.execute("ALTER TABLE %s RENAME TO %s"
                                    % (tmp, table))
                    for name in stale_indexes:
                        cur.execute("DROP INDEX IF EXISTS %s" % name)
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
            finally:
                try:
                    cur.close()
                except Exception:
                    pass

    def _migrate_platform_dimension(self) -> None:
        """为 17 张多平台业务表幂等补齐 ``platform`` 列 (默认 ``'douyin'``) 与高频索引。

        每次启动按 ``PRAGMA table_info`` 实际列集合判断，天然幂等：
          * 若表缺少 ``platform`` 列则执行 ``ALTER TABLE ... ADD COLUMN platform TEXT NOT NULL DEFAULT 'douyin'``；
          * 为 5 张高频查询表补建 ``ix_<table>_platform`` 索引；
          * 清理 ``_cols_cache``，确保 ``_cols_of()`` 与租户 SQL 改写器立即感知最新列集合。
        """
        with self._lock:
            cur = self._conn.cursor()
            try:
                existing = {
                    r[0]
                    for r in cur.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                altered = False
                for table in _PLATFORM_MIGRATE_TABLES:
                    if table not in existing:
                        continue
                    cols = {
                        str(r[1]).lower()
                        for r in cur.execute(
                            "PRAGMA table_info(%s)" % table
                        ).fetchall()
                    }
                    if "platform" not in cols:
                        cur.execute(
                            "ALTER TABLE %s ADD COLUMN platform TEXT NOT NULL DEFAULT 'douyin'"
                            % table
                        )
                        altered = True
                for table in _PLATFORM_INDEX_TABLES:
                    if table not in existing:
                        continue
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS ix_%s_platform ON %s(platform)"
                        % (table, table)
                    )
                self._conn.commit()
                self._cols_cache.clear()
                if altered:
                    log.info("[store] platform dimension migration applied")
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                try:
                    cur.close()
                except Exception:
                    pass

    # ---------------------------------------------------------------- 写协程
    async def start(self) -> "Store":
        self._migrate_platform_dimension()
        if self._writer is None or self._writer.done():
            self._closed = False
            self._writer = asyncio.create_task(self._writer_loop())
        return self

    async def close(self) -> None:
        """停止接收新写入，排空队列并关闭连接。

        关键点：哨兵必须排在所有已入队写入之后，且写协程不能因为
        ``_closed`` 提前退出；否则停机时最后一批事件会被静默丢弃。
        """
        if self._closed:
            return
        # 与 submit 使用同一把锁: 保证哨兵之后不会再有写入插队。
        async with self._submit_lock:
            self._accepting = False
            await self._q.put(None)
        if self._writer:
            try:
                await asyncio.wait_for(self._writer, timeout=15)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._writer.cancel()
                try:
                    await self._writer
                except (asyncio.CancelledError, Exception):
                    pass
        self._flush()
        self._closed = True
        try:
            with self._lock:
                self._conn.commit()
                self._conn.close()
        except Exception:
            pass

    async def _writer_loop(self) -> None:
        while True:
            timed_out = False
            try:
                item = await asyncio.wait_for(self._q.get(), timeout=BATCH_LINGER)
            except asyncio.TimeoutError:
                item = None
                timed_out = True
            except asyncio.CancelledError:
                break
            force = False
            flush_future = None
            if item is not None:
                if item[0] == _FLUSH:
                    force = True
                    flush_future = item[1] if len(item) > 1 else None
                else:
                    self._buf.append(item)
            if self._buf and (force or len(self._buf) >= BATCH_SIZE
                              or item is None):
                self._flush()
            if flush_future is not None and not flush_future.done():
                try:
                    flush_future.set_result(True)
                except Exception:
                    pass
            if item is None and not timed_out:
                break
        if self._buf:
            self._flush()

    def _dead_letter(self, stmt: str, rows: List[tuple], exc: Exception) -> None:
        """把无法写入的批次落旁路日志，避免静默丢失且不阻塞后续写入。"""
        try:
            path = self.path + ".deadletter.jsonl"
            with open(path, "a", encoding="utf-8") as f:
                for args in rows:
                    f.write(json.dumps({"ts": time.time(), "sql": stmt,
                                        "args": list(args),
                                        "error": "%s: %s" % (
                                            type(exc).__name__, exc)},
                                       ensure_ascii=False, default=str) + "\n")
        except Exception as write_exc:  # noqa: BLE001
            self.last_error = "deadletter: %s: %s" % (
                type(write_exc).__name__, write_exc)

    def _flush(self) -> None:
        """按语句分组提交；一组失败不影响其它组，失败组落 dead-letter。"""
        if not self._buf:
            return
        pending = self._buf
        self._buf = []
        # SEC-44: 按连续相同模板分块 (contiguous chunking)，保持跨语句的时序因果一致性
        chunks: List[Tuple[tuple, List[tuple]]] = []
        for stmt, args in pending:
            key = (stmt, len(args))
            if chunks and chunks[-1][0] == key:
                chunks[-1][1].append(args)
            else:
                chunks.append((key, [args]))
        dead_letters: List[Tuple[str, List[tuple], Exception]] = []
        with self._lock:
            cur = self._conn.cursor()
            for (stmt, _arity), rows in chunks:
                ph = ",".join("?" * len(rows[0]))
                full_sql = stmt.replace("__PH__", ph)
                success = False
                last_exc = None
                # SEC-17: 遇到 transient locked 增加轻量重试 (最多 3 次)
                for attempt in range(3):
                    try:
                        cur.executemany(full_sql, rows)
                        self._conn.commit()
                        self.stats["batches"] += 1
                        self.stats["writes"] += len(rows)
                        success = True
                        break
                    except sqlite3.OperationalError as exc:
                        last_exc = exc
                        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                            try:
                                self._conn.rollback()
                            except Exception:
                                pass
                            time.sleep(0.05 * (attempt + 1))
                            continue
                        else:
                            break
                    except Exception as exc:  # noqa: BLE001
                        last_exc = exc
                        break
                if not success and last_exc is not None:
                    self.stats["errors"] += 1
                    self.last_error = "%s: %s" % (type(last_exc).__name__, last_exc)
                    try:
                        self._conn.rollback()
                    except Exception:
                        pass
                    # SEC-41: 死信写盘移出核心数据库锁，防止锁内文件 I/O 阻塞主线程
                    dead_letters.append((stmt, rows, last_exc))
            try:
                cur.close()
            except Exception:
                pass
        for stmt, rows, exc in dead_letters:
            self._dead_letter(stmt, rows, exc)

    async def submit(self, sql: str, args: Sequence[Any]) -> None:
        """投递一条写操作。sql 里的每组值用 __PH__ 占位。"""
        async with self._submit_lock:
            if not self._accepting:
                raise RuntimeError("Store 已关闭，拒绝新的写入")
            await self._q.put((sql, tuple(args)))

    async def submit_many(self, sql: str, rows: Iterable[Sequence[Any]]) -> int:
        n = 0
        for r in rows:
            await self.submit(sql, r)
            n += 1
        return n

    async def flush(self) -> None:
        """等待队列中**所有**写入真正提交（含先于哨兵的积压项）。"""
        if self._writer is None or self._writer.done():
            while not self._q.empty():
                try:
                    item = self._q.get_nowait()
                    if item[0] is not _FLUSH:
                        self._buf.append(item)
                except Exception:
                    break
            self._flush()
            return
        fut = asyncio.get_running_loop().create_future()
        await self._q.put((_FLUSH, fut))
        await fut

    # ---------------------------------------------------------------- 读
    def query(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self._lock:
            sql2, args2 = self._apply_tenant(sql, args)
            return [dict(r) for r in self._conn.execute(sql2, tuple(args2)).fetchall()]

    def query_authorized(
        self,
        sql: str,
        args: Sequence[Any] = (),
        authorizer: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """在锁保护下先完成租户改写 (含 PRAGMA table_info 缓存填充), 再安装临时 SQLite authorizer 执行只读查询。"""
        with self._lock:
            sql2, args2 = self._apply_tenant(sql, args)
            if authorizer is None:
                return [dict(r) for r in self._conn.execute(sql2, tuple(args2)).fetchall()]
            self._conn.set_authorizer(authorizer)
            try:
                return [dict(r) for r in self._conn.execute(sql2, tuple(args2)).fetchall()]
            finally:
                self._conn.set_authorizer(None)

    def query_one(self, sql: str, args: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        with self._lock:
            sql2, args2 = self._apply_tenant(sql, args)
            r = self._conn.execute(sql2, tuple(args2)).fetchone()
            return dict(r) if r else None

    # ---------------------------------------------------------------- 租户隔离
    def set_tenant_scope(self, scope: Optional[TenantScope]) -> None:
        """设置当前请求的租户上下文 (api.py 每个请求调一次)。

        传 None 表示「无租户上下文」(进程级操作: 启动自愈、后台任务、
        管理员脚本等), 此时不做任何过滤 —— 等同 clear (回哨兵)。

        ⚠ 这是**请求级**状态, 存在模块级 ContextVar 里: 每个 HTTP 请求
        (asyncio task) 各持一份, 并发请求不会互踩 (2026-11-06 审计 P0-2
        修复)。api.py 的中间件负责 set + finally clear。
        """
        _tenant_scope_var.set(scope if scope is not None else _NO_SCOPE)

    def clear_tenant_scope(self) -> None:
        _tenant_scope_var.set(_NO_SCOPE)

    @property
    def tenant_scope(self) -> Optional[TenantScope]:
        """当前协程的租户作用域; 从未设置 (哨兵) 时返回 None。"""
        v = _tenant_scope_var.get()
        return None if v is _NO_SCOPE else v

    # P3-3: 拼 PRAGMA 前的表名 token 白名单。``table`` 参数来自改写器从
    # 用户 SQL 里剥出的 FROM/JOIN token —— 带引号标识符可以把任意字符
    # (引号/分号/注释/空白) 带进这里。虽然引号包裹使真正注入 PRAGMA 语法
    # 的难度极高 (fail-closed 的 re-raise 兜底也一直在), 但校验后拼接串里
    # 只可能出现裸标识符字符, 语法注入面直接清零, 不再依赖"恰好引号闭得
    # 对"这种脆弱推理。
    _TABLE_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    def _cols_of(self, table: str) -> FrozenSet[str]:
        """表列集合 (小写), 进程内缓存。未知表返回空集合。"""
        t = (table or "").lower().strip()
        if not t:
            return frozenset()
        if not self._TABLE_TOKEN_RE.match(t):
            # 非法 token 不拼 PRAGMA、不进缓存: 按"未知表"处理 → 改写器
            # 不对它注入过滤, 而这类表名在 SQLite 里本来就不是合法裸标识符,
            # 用户 SQL 随后的真实执行必然被拒绝 (fail-closed 路径不变)。
            return frozenset()
        cached = self._cols_cache.get(t)
        if cached is not None:
            return cached
        try:
            rows = self._conn.execute("PRAGMA table_info(%s)" % t).fetchall()
            cols = frozenset(str(r[1]).lower() for r in rows)
        except Exception:
            cols = frozenset()
        self._cols_cache[t] = cols
        return cols

    def _apply_tenant(self, sql: str, args: Sequence[Any]
                       ) -> Tuple[str, Tuple[Any, ...]]:
        """按当前租户上下文改写查询。

        三态语义 (2026-11-06 审计 P0-1/P0-2 修复后):
          * ContextVar 从未设置 (哨兵) → 后台任务上下文 (维护循环 rollup/
            prune、采集器、写入队列、插件后台任务) → **维持全量放行旧行为**:
            这些路径没有 HTTP 请求身份, 收紧会让维护任务读不到数据、采集
            写不进库。这是刻意保留的设计, 不是疏漏; 请求链路必须经
            中间件显式 set 真实身份, 绝不允许依赖这个缺省。
          * set 了真实身份 → admin 全量 / 普通租户按列过滤 (改写器内判定)。
          * set 了空租户 ("", False) → owner_id='' 匹配不到任何行、
            account_ids 为空 → 空集 (fail-closed, P0-1 的无身份兜底)。
        """
        scope = self.tenant_scope
        if scope is None:
            return sql, tuple(args)
        try:
            return _rewrite_tenant_sql(sql, args, scope, self._cols_of)
        except Exception:
            # 改写失败**不能静默放行全量数据** —— 那等于把隔离失效。
            # 宁可让这次查询失败, 也不能泄露别人的行。
            raise

    # ---------------------------------------------------------------- 设置
    async def set_setting(self, key: str, value: Any, by: str = "api") -> None:
        await self.submit(
            "INSERT INTO settings(key,value,updated_at,updated_by) VALUES(__PH__) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
            "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
            (key, json.dumps(value, ensure_ascii=False), time.time(), by))
        # SEC-43: 即时刷盘，保证设置读写因果一致性
        await self.flush()

    def get_setting(self, key: str, default: Any = None) -> Any:
        r = self.query_one("SELECT value FROM settings WHERE key=?", (key,))
        if not r:
            return default
        try:
            return json.loads(r["value"])
        except Exception:
            return default

    def all_settings(self) -> Dict[str, Any]:
        out = {}
        for r in self.query("SELECT key,value,updated_at,updated_by FROM settings"):
            try:
                out[r["key"]] = json.loads(r["value"])
            except Exception:
                out[r["key"]] = r["value"]
        return out

    # ---------------------------------------------------------------- 游标
    async def save_cursor(self, key: str, value: Any,
                          account_id: str = "") -> None:
        await self.submit(
            "INSERT INTO cursors(account_id,key,value,updated_at) "
            "VALUES(__PH__) "
            "ON CONFLICT(account_id,key) DO UPDATE SET "
            "value=excluded.value, updated_at=excluded.updated_at",
            (str(account_id or ""), key,
             json.dumps(value, ensure_ascii=False), time.time()))
        # SEC-43: 即时刷盘，保证游标读写因果一致性
        await self.flush()

    def load_cursor(self, key: str, default: Any = None,
                    account_id: str = "") -> Any:
        r = self.query_one(
            "SELECT value FROM cursors WHERE account_id=? AND key=?",
            (str(account_id or ""), key))
        if not r:
            return default
        try:
            return json.loads(r["value"])
        except Exception:
            return default

    @staticmethod
    def account_sql(alias: str = "", account_id: str = "") -> tuple:
        """返回 ``("alias.account_id=?", (account_id,))`` 只读过滤片段。

        账号维度改造后, 历史 analytics 查询仍在按 room_id 聚合; 新增只读
        查询应使用本辅助函数显式限定账号, 避免不同账号的数据串在一起。
        """
        prefix = (str(alias).strip() + ".") if alias else ""
        return ("%saccount_id=?" % prefix, (str(account_id or ""),))

    # ---------------------------------------------------------------- 业务写入
    async def write_aweme_stats(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        sql = ("INSERT OR REPLACE INTO aweme_stats"
               "(aweme_id,collected_at,author_id,nickname,media_type,title,create_time,"
               "duration_ms,digg_count,comment_count,share_count,collect_count,play_count,"
               "download_count,forward_count,owner_id) VALUES(__PH__)")
        now = time.time()
        for r in rows:
            st = r.get("statistics") or {}
            aw = r.get("aweme") or r
            await self.submit(sql, (
                str(r.get("aweme_id") or aw.get("aweme_id")),
                r.get("collected_at") or now,
                str((r.get("author") or aw.get("author") or {}).get("uid")
                    or aw.get("author_id") or ""),
                (r.get("author") or aw.get("author") or {}).get("nickname") or aw.get("nickname"),
                r.get("media_type") if r.get("media_type") is not None
                else aw.get("media_type"),
                (aw.get("desc") or aw.get("title") or "")[:500],
                aw.get("create_time"),
                aw.get("duration"),
                st.get("digg_count"), st.get("comment_count"), st.get("share_count"),
                st.get("collect_count"), st.get("play_count"),
                st.get("download_count"), st.get("forward_count"),
                self._current_owner(),
            ))

    async def write_room_sample(self, s: Dict[str, Any]) -> None:
        ts = s.get("ts") or time.time()
        account_id = str(s.get("account_id") or "")
        await self.submit(
            "INSERT OR REPLACE INTO room_samples"
            "(account_id,room_id,ts,title,anchor_id,anchor_name,status,"
            " online_user_count,online_bucket,stat_unlabeled_6,danmaku_total,"
            " danmaku_speech,danmaku_rate_per_min,unique_speakers,show_cart,"
            " like_count) VALUES(__PH__)",
            (account_id, str(s.get("room_id")), ts, s.get("title"),
             s.get("anchor_id"), s.get("anchor_name"), s.get("status"),
             s.get("online_user_count"), s.get("online_bucket"),
             s.get("stat_unlabeled_6"), s.get("danmaku_total"),
             s.get("danmaku_speech"), s.get("danmaku_rate_per_min"),
             s.get("unique_speakers"), s.get("show_cart"), s.get("like_count")))

    async def write_danmaku(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        sql = ("INSERT OR REPLACE INTO danmaku"
               "(account_id,room_id,msg_id,ts,user_id,nickname,content,"
               " is_lottery,tokens) VALUES(__PH__)")
        for m in rows:
            await self.submit(sql, (
                str(m.get("account_id") or ""),
                str(m.get("room_id")), str(m.get("msg_id")),
                m.get("ts") or time.time(), m.get("user_id"), m.get("nickname"),
                m.get("content"), 1 if m.get("is_lottery") else 0,
                json.dumps(m.get("tokens") or [], ensure_ascii=False)))

    async def write_gift_events(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        sql = ("INSERT OR REPLACE INTO gift_events"
               "(account_id,room_id,ts,token,gift_name,gift_id,diamond_count,"
               " diamond_total,nickname,user_id) VALUES(__PH__)")
        for g in rows:
            await self.submit(sql, (
                str(g.get("account_id") or ""),
                str(g.get("room_id")), g.get("ts") or time.time(),
                g.get("token"), g.get("gift_name"), g.get("gift_id"),
                g.get("diamond_count"), g.get("diamond_total"),
                g.get("nickname"), g.get("user_id")))

    async def write_rank_snapshot(self, room_id: str, rank_type: str,
                                  users: List[Dict[str, Any]],
                                  account_id: str = "") -> None:
        if not users:
            return
        now = time.time()
        aid = str(account_id or "")
        sql = ("INSERT OR REPLACE INTO rank_snapshots"
               "(account_id,room_id,rank_type,collected_at,rank_index,user_id,"
               " nickname,score,display_id,sec_uid,raw) VALUES(__PH__)")
        for u in users:
            await self.submit(sql, (
                aid, str(room_id), rank_type, now, u.get("rank"), u.get("user_id"),
                u.get("nickname"), u.get("score"), u.get("display_id"),
                u.get("sec_uid"), json.dumps(u, ensure_ascii=False)[:2000]))

    async def write_lottery(self, room_id: str, lottery_id: str,
                            d: Dict[str, Any], account_id: str = "") -> None:
        lot = d.get("lottery") or {}
        mine = d.get("my_rights") or {}
        uc = mine.get("user_condition") or {}
        await self.submit(
            "INSERT OR REPLACE INTO lottery_snapshots"
            "(account_id,room_id,lottery_id,collected_at,status,start_time,"
            " draw_time,count_down,candidate_num,my_has_command,my_is_watching,"
            " my_has_follow,my_has_gift,raw) VALUES(__PH__)",
            (str(account_id or ""), str(room_id), str(lottery_id), time.time(),
             lot.get("status"), lot.get("start_time"), lot.get("draw_time"),
             lot.get("count_down"), lot.get("candidate_num"),
             1 if uc.get("has_command") else 0, 1 if uc.get("is_watching") else 0,
             1 if uc.get("has_follow") else 0, 1 if uc.get("has_gift") else 0,
             json.dumps(d, ensure_ascii=False)[:4000]))

    # ------------------------------------------- 直播引擎: R5/R7/R9/R1 落库
    async def write_live_gifts(self, rows: List[Dict[str, Any]]) -> int:
        """礼物流水 (一条弹幕里识别出的每个口令一行)。msg_id 兜底去重。"""
        n = 0
        sql = ("INSERT OR REPLACE INTO live_gifts"
               "(account_id,room_id,msg_id,ts,user_id,nickname,token,"
               " gift_name,gift_id,diamond_count,qty) VALUES(__PH__)")
        for g in rows:
            if not g.get("msg_id") or not g.get("token"):
                continue
            await self.submit(sql, (
                str(g.get("account_id") or ""), str(g.get("room_id")),
                str(g.get("msg_id")), g.get("ts") or time.time(),
                str(g.get("user_id") or ""), g.get("nickname"),
                str(g.get("token")), g.get("gift_name"),
                g.get("gift_id") if isinstance(g.get("gift_id"), int) else None,
                g.get("diamond_count")
                if isinstance(g.get("diamond_count"), int) else None,
                max(1, int(g.get("qty") or 1))))
            n += 1
        return n

    def live_gifts_recent(self, room_id: str, minutes: int = 0,
                          account_id: str = "", limit: int = 60) -> List[Dict[str, Any]]:
        """原始流水 (倒序)。minutes=0 -> 自监控开始的全量 (长程)。"""
        where = "room_id=?"
        args: List[Any] = [str(room_id)]
        if minutes > 0:
            where += " AND ts>=?"
            args.append(time.time() - minutes * 60)
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        args.append(max(1, int(limit)))
        return self.query(
            "SELECT * FROM live_gifts WHERE " + where +
            " ORDER BY ts DESC LIMIT ?", tuple(args))

    def live_gifts_rank(self, room_id: str, minutes: int = 0,
                        account_id: str = "", limit: int = 50) -> List[Dict[str, Any]]:
        """按用户聚合的本地贡献榜 (只认真实数字 uid, 同发言榜口径)。"""
        where = ("room_id=? AND COALESCE(user_id,'')<>''"
                 " AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111'")
        args: List[Any] = [str(room_id)]
        if minutes > 0:
            where += " AND ts>=?"
            args.append(time.time() - minutes * 60)
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        rows = self.query(
            "SELECT user_id, "
            " (SELECT nickname FROM live_gifts x WHERE x.room_id=live_gifts.room_id"
            "   AND x.user_id=live_gifts.user_id"
            "   AND COALESCE(x.nickname,'')<>'' ORDER BY x.ts DESC LIMIT 1) nickname,"
            " COUNT(*) cnt, SUM(COALESCE(qty,1)) qty_total,"
            " SUM(COALESCE(diamond_count,0)*COALESCE(qty,1)) diamond_total,"
            " MIN(ts) first_ts, MAX(ts) last_ts,"
            " GROUP_CONCAT(DISTINCT gift_name) gift_names"
            " FROM live_gifts WHERE " + where +
            " GROUP BY user_id"
            " ORDER BY diamond_total DESC, qty_total DESC, last_ts DESC LIMIT ?",
            tuple(args + [max(1, int(limit))]))
        out = []
        for r in rows:
            d = dict(r)
            d["gifts"] = [
                {"gift_name": gr["gift_name"],
                 "gift_id": gr.get("gift_id"),
                 "qty": int(gr.get("qty") or 0),
                 "diamond_total": int(gr.get("d") or 0),
                 "events": int(gr.get("c") or 0),
                 "last_ts": gr.get("last_ts")}
                for gr in self.query(
                    "SELECT gift_name, MAX(gift_id) gift_id, SUM(COALESCE(qty,1)) qty,"
                    " SUM(COALESCE(diamond_count,0)*COALESCE(qty,1)) d,"
                    " COUNT(*) c, MAX(ts) last_ts"
                    " FROM live_gifts WHERE room_id=? AND user_id=?" +
                    (" AND account_id=?" if account_id else "") +
                    " GROUP BY gift_name ORDER BY d DESC",
                    tuple([str(room_id), str(r["user_id"])]
                          + ([str(account_id)] if account_id else [])))]
            out.append(d)
        return out

    def live_gifts_totals(self, room_id: str, minutes: int = 0,
                          account_id: str = "") -> Dict[str, Any]:
        where = "room_id=?"
        args: List[Any] = [str(room_id)]
        if minutes > 0:
            where += " AND ts>=?"
            args.append(time.time() - minutes * 60)
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        r = self.query_one(
            "SELECT COUNT(*) event_rows,"
            " SUM(COALESCE(qty,1)) qty_total,"
            " SUM(COALESCE(diamond_count,0)*COALESCE(qty,1)) diamond_total,"
            " COUNT(DISTINCT CASE WHEN COALESCE(user_id,'')<>''"
            "   AND user_id NOT GLOB '*[^0-9]*' AND user_id<>'111111'"
            "   THEN user_id END) real_users,"
            " COUNT(DISTINCT gift_name) gift_kinds,"
            " MIN(ts) since_ts, MAX(ts) last_ts"
            " FROM live_gifts WHERE " + where, tuple(args))
        return dict(r or {})

    async def upsert_moderators(self, room_id: str,
                                users: List[Dict[str, Any]],
                                account_id: str = "") -> None:
        """房间身份名单 (主播/房管)。同 (account,room,user,role) 覆盖更新。"""
        if not users:
            return
        now = time.time()
        sql = ("INSERT OR REPLACE INTO live_moderators"
               "(account_id,room_id,user_id,role,nickname,source,inferred,"
               " evidence,updated_at) VALUES(__PH__)")
        for u in users:
            if not u.get("user_id") or not u.get("role"):
                continue
            await self.submit(sql, (
                str(account_id or ""), str(room_id), str(u["user_id"]),
                str(u["role"]), u.get("nickname"), str(u.get("source") or ""),
                1 if u.get("inferred") else 0,
                json.dumps(u.get("evidence") or {}, ensure_ascii=False,
                           default=str)[:2000], now))

    def live_moderators_list(self, room_id: str, account_id: str = ""
                             ) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM live_moderators WHERE room_id=?" +
            (" AND account_id=?" if account_id else "") +
            " ORDER BY role, updated_at DESC",
            tuple([str(room_id)] + ([str(account_id)] if account_id else [])))

    async def write_autodm_log(self, row: Dict[str, Any]) -> int:
        """自动私信审计: 每次触发决策 / 发送 / 跳过原因一行。"""
        await self.submit(
            "INSERT INTO live_autodm_log"
            "(account_id,room_id,user_id,nickname,decision,reason,"
            " speech_count,threshold,text_preview,ts) VALUES(__PH__)",
            (str(row.get("account_id") or ""), str(row.get("room_id")),
             str(row.get("user_id") or ""), row.get("nickname"),
             str(row.get("decision") or ""), str(row.get("reason") or ""),
             row.get("speech_count")
             if isinstance(row.get("speech_count"), int) else None,
             row.get("threshold")
             if isinstance(row.get("threshold"), int) else None,
             str(row.get("text_preview") or "")[:500],
             row.get("ts") or time.time()))
        return 1

    def autodm_actioned(self, account_id: str, room_id: str,
                        user_id: str) -> Optional[Dict[str, Any]]:
        """该用户是否已被私信过 (含真实发出后的失败, 失败也计次防重复打扰)。
        skipped/dry_run 不算 —— 闸门问题解除后仍可补发一次。"""
        return self.query_one(
            "SELECT * FROM live_autodm_log WHERE account_id=? AND room_id=?"
            " AND user_id=? AND decision IN ('sent','failed')"
            " ORDER BY ts DESC LIMIT 1",
            (str(account_id), str(room_id), str(user_id)))

    def autodm_sent_recent(self, account_id: str, minutes: int = 60) -> int:
        """近 N 分钟真实发送条数 (分钟/小时限流用, 全房间共享配额)。"""
        r = self.query_one(
            "SELECT COUNT(*) c FROM live_autodm_log WHERE account_id=?"
            " AND decision='sent' AND ts>=?",
            (str(account_id), time.time() - minutes * 60))
        return int((r or {}).get("c") or 0)

    def autodm_logs(self, room_id: Optional[str] = None,
                    account_id: Optional[str] = None,
                    limit: int = 100) -> List[Dict[str, Any]]:
        where = "1=1"
        args: List[Any] = []
        if room_id:
            where += " AND room_id=?"
            args.append(str(room_id))
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        args.append(max(1, int(limit)))
        return self.query(
            "SELECT * FROM live_autodm_log WHERE " + where +
            " ORDER BY ts DESC LIMIT ?", tuple(args))

    def autodm_stats(self, account_id: Optional[str] = None
                     ) -> Dict[str, int]:
        where = ("WHERE account_id=?" if account_id else "")
        args = (str(account_id),) if account_id else ()
        rows = self.query(
            "SELECT decision, COUNT(*) c FROM live_autodm_log " + where +
            " GROUP BY decision", args)
        return {r["decision"]: int(r["c"] or 0) for r in rows}

    async def write_lottery_log(self, row: Dict[str, Any]) -> int:
        """福袋自动化决策审计 (43913 / 条件缺失 / 口令能力缺失 / 参与 / 监控)。"""
        await self.submit(
            "INSERT INTO live_lottery_log"
            "(account_id,room_id,lottery_id,decision,reasons,gathers,"
            " status_code,ts) VALUES(__PH__)",
            (str(row.get("account_id") or ""), str(row.get("room_id")),
             str(row.get("lottery_id") or ""),
             str(row.get("decision") or ""),
             json.dumps(row.get("reasons") or [], ensure_ascii=False,
                        default=str)[:3000],
             json.dumps(row.get("gathers") or {}, ensure_ascii=False,
                        default=str)[:4000],
             row.get("status_code")
             if isinstance(row.get("status_code"), int) else None,
             row.get("ts") or time.time()))
        return 1

    def lottery_log_list(self, room_id: Optional[str] = None,
                         account_id: Optional[str] = None,
                         limit: int = 100) -> List[Dict[str, Any]]:
        where = "1=1"
        args: List[Any] = []
        if room_id:
            where += " AND room_id=?"
            args.append(str(room_id))
        if account_id:
            where += " AND account_id=?"
            args.append(str(account_id))
        args.append(max(1, int(limit)))
        return self.query(
            "SELECT * FROM live_lottery_log WHERE " + where +
            " ORDER BY ts DESC LIMIT ?", tuple(args))

    def lottery_last_log(self, account_id: str, room_id: str,
                         lottery_id: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM live_lottery_log WHERE account_id=? AND room_id=?"
            " AND lottery_id=? ORDER BY ts DESC LIMIT 1",
            (str(account_id), str(room_id), str(lottery_id)))

    async def write_user_profile(self, uid: str, p: Dict[str, Any]) -> None:
        await self.submit(
            "INSERT OR REPLACE INTO user_profiles"
            "(user_id,collected_at,sec_uid,nickname,signature,aweme_count,follower_count,"
            " following_count,total_favorited,ip_location,raw,owner_id) VALUES(__PH__)",
            (str(uid), time.time(), p.get("sec_uid"), p.get("nickname"), p.get("signature"),
             p.get("aweme_count"), p.get("follower_count"), p.get("following_count"),
             p.get("total_favorited"), p.get("ip_location"),
             json.dumps(p, ensure_ascii=False)[:8000],
             self._current_owner()))

    async def log_event(self, topic: str, payload: Any, room_id: Optional[str] = None,
                        source: str = "core",
                        account_id: Optional[str] = None) -> None:
        await self.submit(
            "INSERT INTO event_log(ts,topic,room_id,payload,source,account_id)"
            " VALUES(__PH__)",
            (time.time(), topic, room_id,
             json.dumps(payload, ensure_ascii=False, default=str)[:8000], source,
             str(account_id or "")))

    # --------------------------------------------------------------- IM 落库
    async def write_im_conversations(self, account_id: str,
                                     rows: List[Dict[str, Any]]) -> int:
        """幂等写入会话 (按 account_id + conversation_id)。"""
        if not rows:
            return 0
        now = time.time()
        # pinned 列 NOT NULL: 服务端没下发 setting 的行不能显式插 NULL。把
        # 这两类拆开写：未下发时 INSERT 省略 pinned（新行走 DEFAULT 0，
        # 冲突时完全不碰 pinned）；明确下发时才用 excluded.pinned 覆盖。
        unpinned_payload = []
        pinned_payload = []
        for r in rows:
            if not r.get("conversation_id"):
                continue
            pin = r.get("pinned")
            if pin is not None:
                pin = 1 if pin else 0
            common = (
                account_id, r.get("conversation_id") or "", r.get("peer_uid"),
                r.get("peer_sec_uid"), r.get("conversation_short_id"),
                r.get("conv_type") or r.get("type"),
                json.dumps(r.get("ext") or {},
                           ensure_ascii=False, default=str),
                r.get("create_time"), r.get("update_time"), now,
                r.get("nickname"), r.get("avatar"),
                r.get("pinned_at"), r.get("muted"), r.get("favorite"),
            )
            if pin is None:
                unpinned_payload.append(common)
            else:
                pinned_payload.append(common[:12] + (pin,) + common[12:])
        if not unpinned_payload and not pinned_payload:
            return 0

        common_update = (
            # 保留已解析的 nickname/avatar：重同步不能把昵称冲掉，群名直接保留
            # 设置类字段只在服务端本轮明确下发时才覆盖本地值。
            "ON CONFLICT(account_id,conversation_id) DO UPDATE SET "
            "peer_uid=excluded.peer_uid,"
            "peer_sec_uid=COALESCE(NULLIF(excluded.peer_sec_uid,''),"
            "                     im_conversations.peer_sec_uid),"
            "conversation_short_id=COALESCE(excluded.conversation_short_id,"
            "                     im_conversations.conversation_short_id),"
            "conv_type=excluded.conv_type,ext=excluded.ext,"
            "create_time=COALESCE(im_conversations.create_time,"
            "                     excluded.create_time),"
            "update_time=COALESCE(excluded.update_time,"
            "                     im_conversations.update_time),"
            "nickname=COALESCE(NULLIF(excluded.nickname,''),"
            "                  im_conversations.nickname),"
            "avatar=COALESCE(NULLIF(excluded.avatar,''),"
            "                im_conversations.avatar),"
            "pinned_at=COALESCE(excluded.pinned_at,"
            "                   im_conversations.pinned_at),"
            "muted=COALESCE(excluded.muted, im_conversations.muted),"
            "favorite=COALESCE(excluded.favorite, im_conversations.favorite),"
            "synced_at=excluded.synced_at")
        if unpinned_payload:
            await self.submit_many(
                "INSERT INTO im_conversations(account_id,"
                "conversation_id,peer_uid,peer_sec_uid,conversation_short_id,"
                "conv_type,ext,create_time,update_time,synced_at,"
                "nickname,avatar,"
                "pinned_at,muted,favorite) VALUES(__PH__) " + common_update,
                unpinned_payload)
        if pinned_payload:
            await self.submit_many(
                "INSERT INTO im_conversations(account_id,"
                "conversation_id,peer_uid,peer_sec_uid,conversation_short_id,"
                "conv_type,ext,create_time,update_time,synced_at,"
                "nickname,avatar,"
                "pinned,pinned_at,muted,favorite) VALUES(__PH__) "
                + common_update +
                ",pinned=COALESCE(excluded.pinned, im_conversations.pinned)",
                pinned_payload)
        return len(unpinned_payload) + len(pinned_payload)

    async def im_update_conv_profile(self, account_id: str,
                                     conversation_id: str,
                                     nickname: Optional[str],
                                     avatar: Optional[str]) -> None:
        """回填会话对方昵称/头像（profile_at 记录解析时间）。"""
        await self.submit(
            "UPDATE im_conversations SET nickname=?, avatar=?, profile_at=? "
            "WHERE account_id=? AND conversation_id=?",
            (nickname, avatar, time.time(), account_id, conversation_id))

    async def set_im_conv_pinned(self, account_id: str,
                                 conversation_id: str,
                                 pinned: bool) -> bool:
        """本地置顶/取消置顶；返回是否命中了已有会话。

        服务端 #51 设置信息缺失时由控制台补位。直接执行 + commit（不走
        写协程）以便把 rowcount 同步返回给 API；锁与写协程保持一致。
        """
        pinned_at = time.time() if pinned else None
        with self._lock:
            cur = self._conn.execute(
                "UPDATE im_conversations SET pinned=?, pinned_at=? "
                "WHERE account_id=? AND conversation_id=?",
                (1 if pinned else 0, pinned_at, account_id, conversation_id))
            n = cur.rowcount
            self._conn.commit()
            cur.close()
        return bool(n > 0)

    def delete_im_conversations(self, account_id: str,
                                conversation_ids: List[str],
                                with_messages: bool = True) -> Dict[str, int]:
        """直接删除会话记录（含置顶行）；可选同时删除该会话消息。"""
        ids = [str(x) for x in (conversation_ids or []) if str(x).strip()]
        if not ids:
            return {"conversations": 0, "messages": 0}
        # SQLite 变量上限保守处理
        ids = ids[:400]
        qs = ",".join("?" for _ in ids)
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM im_conversations WHERE account_id=? "
                "AND conversation_id IN (%s)" % qs,
                [account_id] + ids)
            n_conv = cur.rowcount
            n_msg = 0
            if with_messages:
                cur2 = self._conn.execute(
                    "DELETE FROM im_messages WHERE account_id=? "
                    "AND conversation_id IN (%s)" % qs,
                    [account_id] + ids)
                n_msg = cur2.rowcount
                cur2.close()
            self._conn.commit()
            cur.close()
        return {"conversations": int(n_conv), "messages": int(n_msg)}

    def im_convs_missing_profile(self, account_id: str,
                                 limit: int = 50,
                                 force: bool = False,
                                 only_with_messages: bool = False) -> List[Dict[str, Any]]:
        """找出「有 peer_sec_uid 但还没有昵称」的会话，供反查。"""
        sql = ("SELECT conversation_id, peer_uid, peer_sec_uid FROM im_conversations "
               "WHERE account_id=? AND peer_sec_uid IS NOT NULL "
               "AND peer_sec_uid <> ''")
        if only_with_messages:
            sql += (" AND EXISTS (SELECT 1 FROM im_messages m"
                    " WHERE m.account_id=im_conversations.account_id"
                    " AND m.conversation_id=im_conversations.conversation_id)")
        if not force:
            sql += " AND (nickname IS NULL OR nickname = '')"
        sql += " ORDER BY COALESCE(update_time, create_time) DESC LIMIT ?"
        return self.query(sql, (account_id, int(limit)))

    async def write_im_messages(self, account_id: str,
                                rows: List[Dict[str, Any]]) -> int:
        """幂等写入消息 (按 account_id + server_message_id)。"""
        if not rows:
            return 0
        now = time.time()
        payload = [
            (account_id, str(r.get("server_message_id") or ""),
             r.get("conversation_id"), r.get("conversation_short_id"),
             r.get("message_type"), r.get("sender_uid"),
             json.dumps(r.get("sec_sender") or {}, ensure_ascii=False,
                        default=str),
             r.get("content"),
             json.dumps(r.get("ext") or {}, ensure_ascii=False, default=str),
             r.get("create_time"), r.get("version"), r.get("status"), now,
             # content_obj: 完整内容 JSON (dict→json; 缺失为 NULL)
             json.dumps(r.get("content_obj"),
                        ensure_ascii=False, default=str)
             if isinstance(r.get("content_obj"), dict) else None)
            for r in rows if r.get("server_message_id")]
        if not payload:
            return 0
        await self.submit_many(
            "INSERT INTO im_messages(account_id,server_message_id,"
            "conversation_id,conversation_short_id,message_type,sender_uid,"
            "sec_sender,content,ext,create_time,msg_version,status,synced_at,"
            "content_obj)"
            " VALUES(__PH__)"
            " ON CONFLICT(account_id,server_message_id) DO UPDATE SET"
            " conversation_id=COALESCE(excluded.conversation_id,"
            "                          im_messages.conversation_id),"
            " conversation_short_id=COALESCE(excluded.conversation_short_id,"
            "                                im_messages.conversation_short_id),"
            " message_type=COALESCE(excluded.message_type,"
            "                       im_messages.message_type),"
            " sender_uid=COALESCE(excluded.sender_uid,"
            "                     im_messages.sender_uid),"
            " content=COALESCE(excluded.content, im_messages.content),"
            " create_time=COALESCE(excluded.create_time,"
            "                      im_messages.create_time),"
            " msg_version=COALESCE(excluded.msg_version,"
            "                      im_messages.msg_version),"
            " status=COALESCE(excluded.status, im_messages.status),"
            " content_obj=COALESCE(excluded.content_obj,"
            "                      im_messages.content_obj),"
            " synced_at=excluded.synced_at",
            payload)
        return len(payload)

    def im_conversations(self, account_id: str, limit: int = 100,
                         offset: int = 0,
                         inactive_days: int = 30,
                         include_pinned: bool = True) -> List[Dict[str, Any]]:
        """会话列表：置顶优先，其次按最近活跃倒序。

        时间戳单位实测不统一：会话表的 update_time/create_time 是**秒**
        （服务端下发），消息表的 create_time 是**毫秒**。
        ``last_active`` 统一为秒：最新消息时间 > 会话 update/create > synced_at。
        ``inactive_days > 0`` 时用 HAVING 过滤超期会话；``include_pinned=False``
        时置顶会话也按同一时间窗隐藏。
        """
        cutoff = time.time() - int(inactive_days) * 86400 if inactive_days > 0 else None
        sql = (
            "SELECT c.*, "
            "  MAX(m.create_time) AS _max_msg_ms, "
            "  COUNT(m.server_message_id) AS _msg_count, "
            "  COALESCE(MAX(m.create_time) / 1000.0, c.update_time, "
            "           c.create_time, c.synced_at) AS _last_active "
            "FROM im_conversations c "
            "LEFT JOIN im_messages m ON m.account_id = c.account_id "
            " AND m.conversation_id = c.conversation_id "
            "WHERE c.account_id=? "
            "GROUP BY c.account_id, c.conversation_id ")
        args: List[Any] = [account_id]
        # 2026-10-28: 不再用「必须有本地消息」过滤。消息窗口只覆盖最近
        # 148 条，按它过滤会把服务端 100 个会话砍到 6 个；空壳/陈旧会话
        # 交给 inactive_days 时间窗隐藏。
        having = []
        if cutoff is not None:
            having.append("(_last_active >= ?"
                          + (" OR c.pinned = 1" if include_pinned else "") + ")")
            args.append(cutoff)
        if having:
            sql += "HAVING " + " AND ".join(having) + " "
        sql += (
            "ORDER BY c.pinned DESC, "
            # pinned_at 只对置顶行有意义；取消置顶/服务端未回传时间时不能
            # 让残留的旧 pinned_at 把普通会话顶到最近会话前面。
            "  CASE WHEN c.pinned = 1 THEN COALESCE(c.pinned_at, 0) ELSE 0 END DESC, "
            "  _last_active DESC, c.synced_at DESC "
            "LIMIT ? OFFSET ?")
        args += [int(limit), int(offset)]
        rows = self.query(sql, tuple(args))
        for r in rows:
            r.pop("_max_msg_ms", None)
            last_active = r.pop("_last_active", None)
            cnt = r.pop("_msg_count", None)
            r["msg_count"] = int(cnt or 0)
            r["last_active_at"] = (float(last_active)
                                   if last_active is not None else None)
            r["pinned"] = int(r.get("pinned") or 0)
            # 规范化成秒（防毫秒混入）
            for k in ("update_time", "create_time"):
                v = r.get(k)
                if v and float(v) > 1e12:
                    r[k] = float(v) / 1000.0
            # 若是群聊但 nickname 为空，以群聊 short_id 作为默认展示名
            if r.get("conv_type") == 2 and not r.get("nickname"):
                r["nickname"] = "群聊 " + str(r.get("conversation_short_id") or r.get("conversation_id") or "")
        return rows

    def im_conversations_hidden_count(self, account_id: str,
                                      inactive_days: int = 30) -> int:
        """统计被 ``inactive_days`` 年龄过滤掉的非置顶会话数。"""
        if inactive_days <= 0:
            return 0
        cutoff = time.time() - int(inactive_days) * 86400
        row = self.query_one(
            "SELECT COUNT(*) AS c FROM ("
            "  SELECT c.conversation_id, "
            "    COALESCE(MAX(m.create_time) / 1000.0, c.update_time, "
            "             c.create_time, c.synced_at) AS last_active "
            "  FROM im_conversations c "
            "  LEFT JOIN im_messages m ON m.account_id = c.account_id "
            "   AND m.conversation_id = c.conversation_id "
            "  WHERE c.account_id=? AND COALESCE(c.pinned, 0) = 0 "
            "  GROUP BY c.account_id, c.conversation_id "
            "  HAVING last_active < ?"
            ") x", (account_id, cutoff))
        return int((row or {}).get("c") or 0)

    def im_messages(self, account_id: str,
                    conversation_id: Optional[str] = None,
                    limit: int = 100, offset: int = 0,
                    since: Optional[float] = None,
                    before: Optional[float] = None,
                    before_smi: Optional[str] = None) -> List[Dict[str, Any]]:
        # 文本消息体不带 conversation_id，按 short_id 关联会话表兜底，
        # 这样历史 NULL 行也能在会话详情/摘要里出现。
        sql = ("SELECT m.*, COALESCE(m.conversation_id, c.conversation_id) "
               "AS conversation_id FROM im_messages m "
               "LEFT JOIN im_conversations c ON c.account_id=m.account_id "
               "AND c.conversation_short_id=m.conversation_short_id "
               "WHERE m.account_id=?")
        args: List[Any] = [account_id]
        if conversation_id:
            sql += " AND COALESCE(m.conversation_id, c.conversation_id)=?"
            args.append(conversation_id)
        if since:
            # 实测接口俯拾单位混用: before 是毫秒游标, 而输出行 create_time
            # 已归一成秒。since 也统一按毫秒比较, 秒级输入 (<1e11) 自动 ×1000,
            # 避免调用方传秒时毫秒比较恒真 → since 过滤静默失效。
            sv = float(since)
            if 0 < sv < 1e11:
                sv = sv * 1000.0
            sql += " AND m.create_time>=?"
            args.append(sv)
        if before:
            # 2026-10-21: 翻历史页用 (毫秒, 早于该时刻) 过滤, 不用 offset ——
            # ORDER BY create_time DESC + offset 在有新消息到达后边界会漂移
            # (漏/重), before 锚在"当前最旧一条"上就永不漂。
            # 配 before_smi 组成复合键集锚 (ct, smi): 同毫秒伴行 (50001 已读
            # 突发常见) 按 server_message_id 续翻, 组比页大也不死循环;
            # CAST(INTEGER) 抵抗秒→毫秒往返的浮点噪声。无 smi 时退回纯毫秒。
            if before_smi:
                sql += (" AND (m.create_time < CAST(? AS INTEGER) OR "
                        "(CAST(m.create_time AS INTEGER) = CAST(? AS INTEGER) "
                        "AND m.server_message_id < ?))")
                args += [float(before), float(before), str(before_smi)]
            else:
                sql += " AND m.create_time < CAST(? AS INTEGER)"
                args.append(float(before))
        sql += (" ORDER BY m.create_time DESC, m.server_message_id DESC "
                "LIMIT ? OFFSET ?")
        args += [int(limit), int(offset)]
        rows = self.query(sql, tuple(args))
        for r in rows:
            # 消息 create_time 实测是毫秒；统一换算成秒给前端，
            # 否则时间列显示成几万年后、ago() 也不对。
            v = r.get("create_time")
            if v and float(v) > 1e12:
                r["create_time"] = float(v) / 1000.0
        return rows

    # ---------------------------------------------------- 关注主播 (直播开播)
    def list_followed(self, account_id: str) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM followed_anchors WHERE account_id=? "
            "ORDER BY live_status DESC, COALESCE(last_live_at,0) DESC, "
            "COALESCE(nickname,anchor_id)", (account_id,))

    def get_followed(self, account_id: str, anchor_id: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM followed_anchors WHERE account_id=? AND anchor_id=?",
            (account_id, str(anchor_id)))

    def upsert_followed(self, account_id: str, anchor_id: str,
                        nickname: str = "", avatar: str = "",
                        web_rid: str = "", auto_record: bool = True) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO followed_anchors(account_id,anchor_id,nickname,"
                "avatar,web_rid,room_id,auto_record,enabled,live_status,"
                "created_at) VALUES(?,?,?,?,?,NULL,?,?,NULL,?) "
                "ON CONFLICT(account_id,anchor_id) DO UPDATE SET "
                "nickname=COALESCE(NULLIF(excluded.nickname,''),"
                "                 followed_anchors.nickname),"
                "avatar=COALESCE(NULLIF(excluded.avatar,''),"
                "                followed_anchors.avatar),"
                "web_rid=COALESCE(NULLIF(excluded.web_rid,''),"
                "                 followed_anchors.web_rid),"
                "auto_record=excluded.auto_record,"
                "enabled=1",
                (account_id, str(anchor_id), nickname or "", avatar or "",
                 web_rid or "", 1 if auto_record else 0, 1, now))
            self._conn.commit()

    def delete_followed(self, account_id: str, anchor_id: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM followed_anchors WHERE account_id=? AND anchor_id=?",
                (account_id, str(anchor_id)))
            n = cur.rowcount
            self._conn.commit()
        return int(n)

    _FOLLOW_FIELDS = ("auto_record", "enabled", "nickname", "avatar",
                      "web_rid", "room_id", "live_status", "last_check",
                      "last_live_at", "last_error")

    def update_followed(self, account_id: str, anchor_id: str,
                        **fields: Any) -> None:
        cols = [k for k in fields if k in self._FOLLOW_FIELDS]
        if not cols:
            return
        sql = ("UPDATE followed_anchors SET " +
               ",".join("%s=?" % k for k in cols) +
               " WHERE account_id=? AND anchor_id=?")
        args = [fields[k] for k in cols]
        args += [account_id, str(anchor_id)]
        with self._lock:
            self._conn.execute(sql, tuple(args))
            self._conn.commit()

    # ------------------------------------------------ 开播场次历史 (时间线)
    def open_live_session(self, account_id: str, anchor_id: str,
                          room_id: str = "", nickname: str = "",
                          recorded: bool = False) -> int:
        """开播：写入场次并返回 id（同一主播已有未结束场次则复用）。"""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM anchor_live_sessions WHERE account_id=? "
                "AND anchor_id=? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
                (account_id, str(anchor_id))).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE anchor_live_sessions SET room_id=COALESCE(NULLIF(?,''),"
                    "room_id), nickname=COALESCE(NULLIF(?,''),nickname) WHERE id=?",
                    (room_id, nickname, row["id"]))
                self._conn.commit()
                return int(row["id"])
            cur = self._conn.execute(
                "INSERT INTO anchor_live_sessions(account_id,anchor_id,nickname,"
                "room_id,started_at,recorded) VALUES(?,?,?,?,?,?)",
                (account_id, str(anchor_id), nickname or "", room_id or "",
                 now, 1 if recorded else 0))
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def close_live_session(self, account_id: str, anchor_id: str,
                           room_id: str = "", recorded: Optional[bool] = None) -> int:
        """下播：关闭最近一个未结束场次，返回更新的行数。"""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT id, started_at FROM anchor_live_sessions WHERE account_id=? "
                "AND anchor_id=? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
                (account_id, str(anchor_id))).fetchone()
            if not row:
                return 0
            dur = max(0.0, now - float(row["started_at"] or now))
            sets = "ended_at=?, duration_s=?"
            args: List[Any] = [now, dur]
            if recorded is not None:
                sets += ", recorded=?"
                args.append(1 if recorded else 0)
            if room_id:
                sets += ", room_id=?"
                args.append(room_id)
            args.append(int(row["id"]))
            self._conn.execute(
                "UPDATE anchor_live_sessions SET %s WHERE id=?" % sets, tuple(args))
            self._conn.commit()
        return 1

    def mark_live_session_recorded(self, account_id: str, anchor_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE anchor_live_sessions SET recorded=1 WHERE account_id=? "
                "AND anchor_id=? AND ended_at IS NULL", (account_id, str(anchor_id)))
            self._conn.commit()

    def list_live_sessions(self, account_id: str, anchor_id: Optional[str] = None,
                           limit: int = 100) -> List[Dict[str, Any]]:
        sql = ("SELECT * FROM anchor_live_sessions WHERE account_id=?")
        args: List[Any] = [account_id]
        if anchor_id:
            sql += " AND anchor_id=?"
            args.append(str(anchor_id))
        sql += " ORDER BY started_at DESC LIMIT ?"
        args.append(max(1, min(int(limit or 100), 1000)))
        return self.query(sql, args)

    # ---------------------------------------------------- 录像库 (录制白名单)
    def list_library(self, account_id: str) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM recording_library WHERE account_id=? "
            "ORDER BY created_at DESC", (account_id,))

    def get_library(self, account_id: str,
                    anchor_id: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM recording_library WHERE account_id=? AND anchor_id=?",
            (account_id, str(anchor_id)))

    def upsert_library(self, account_id: str, anchor_id: str,
                       nickname: str = "", room_id: str = "",
                       web_rid: str = "", enabled: bool = True) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO recording_library(account_id,anchor_id,nickname,"
                "room_id,web_rid,enabled,created_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(account_id,anchor_id) DO UPDATE SET "
                "nickname=COALESCE(NULLIF(excluded.nickname,''),"
                "                 recording_library.nickname),"
                "room_id=COALESCE(NULLIF(excluded.room_id,''),"
                "                recording_library.room_id),"
                "web_rid=COALESCE(NULLIF(excluded.web_rid,''),"
                "                recording_library.web_rid),"
                "enabled=excluded.enabled",
                (account_id, str(anchor_id), nickname or "", room_id or "",
                 web_rid or "", 1 if enabled else 0, now))
            self._conn.commit()

    def update_library(self, account_id: str, anchor_id: str,
                       **fields: Any) -> None:
        cols = [k for k in fields
                if k in ("enabled", "room_id", "web_rid", "nickname")]
        if not cols:
            return
        sql = ("UPDATE recording_library SET " +
               ",".join("%s=?" % k for k in cols) +
               " WHERE account_id=? AND anchor_id=?")
        args = [fields[k] for k in cols]
        args += [account_id, str(anchor_id)]
        with self._lock:
            self._conn.execute(sql, tuple(args))
            self._conn.commit()

    def delete_library(self, account_id: str, anchor_id: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM recording_library WHERE account_id=? AND anchor_id=?",
                (account_id, str(anchor_id)))
            n = cur.rowcount
            self._conn.commit()
        return int(n)

    def im_counts(self, account_id: str) -> Dict[str, int]:
        return {
            "conversations": (self.query_one(
                "SELECT count(*) c FROM im_conversations WHERE account_id=?",
                (account_id,)) or {}).get("c", 0),
            "messages": (self.query_one(
                "SELECT count(*) c FROM im_messages WHERE account_id=?",
                (account_id,)) or {}).get("c", 0),
        }

    # ---------------------------------------------------- IM 自动回复 (P7)
    async def write_auto_reply(self, row: Dict[str, Any]) -> None:
        await self.submit(
            "INSERT INTO im_auto_replies(account_id,conversation_id,peer_uid,"
            "in_message_id,in_text,out_text,status,reason,model,error,"
            "created_at,sent_at) VALUES(__PH__)",
            (row.get("account_id"), row.get("conversation_id"),
             row.get("peer_uid"), row.get("in_message_id"),
             row.get("in_text"), row.get("out_text"),
             row.get("status") or "pending", row.get("reason"),
             row.get("model"), row.get("error"),
             row.get("created_at") or time.time(), row.get("sent_at")))

    def auto_reply_exists(self, account_id: str,
                          in_message_id: Any) -> bool:
        """是否已处理过同一条入站消息（跨重启去重）。"""
        mid = str(in_message_id or "")
        if not mid:
            return False
        row = self.query_one(
            "SELECT 1 AS hit FROM im_auto_replies"
            " WHERE account_id=? AND in_message_id=? LIMIT 1",
            (account_id, mid))
        return bool(row)

    def auto_replies(self, account_id: str, status: Optional[str] = None,
                     limit: int = 100) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM im_auto_replies WHERE account_id=?"
        args: List[Any] = [account_id]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        args.append(int(limit))
        return self.query(sql, tuple(args))

    def auto_reply_peer_last(self, account_id: str, peer_uid: str) -> float:
        """该会话最近一次成功自动回复的时间 (跨重启冷却)。"""
        row = self.query_one(
            "SELECT MAX(COALESCE(sent_at, created_at)) AS t FROM im_auto_replies"
            " WHERE account_id=? AND peer_uid=? AND status='sent'",
            (account_id, str(peer_uid or "")))
        return float((row or {}).get("t") or 0.0)

    def auto_reply_sent_since(self, account_id: str, since: float) -> int:
        """指定时间后成功发送的自动回复数 (跨重启小时限额)。"""
        row = self.query_one(
            "SELECT COUNT(*) AS n FROM im_auto_replies"
            " WHERE account_id=? AND status='sent'"
            " AND COALESCE(sent_at, created_at) >= ?",
            (account_id, float(since)))
        return int((row or {}).get("n") or 0)

    def auto_reply_stats(self, account_id: str) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in self.query(
                "SELECT status, COUNT(*) n FROM im_auto_replies "
                "WHERE account_id=? GROUP BY status", (account_id,)):
            out[str(r["status"])] = int(r["n"])
        return out

    def claim_auto_reply(self, rid: int) -> bool:
        """原子 CAS 认领一条待发送的私信自动回复记录，防止并发双发。"""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE im_auto_replies SET status='sending' "
                "WHERE id=? AND status IN ('pending', 'draft', 'failed', 'dry_run')",
                (int(rid),),
            )
            self._conn.commit()
            affected = cur.rowcount
            try:
                cur.close()
            except Exception:
                pass
            return affected > 0

    async def resolve_auto_reply(self, rid: int, status: str,
                                 out_text: str = "", by: str = "api") -> bool:
        await self.submit(
            "UPDATE im_auto_replies SET status=?, out_text=COALESCE(NULLIF(?,''),out_text),"
            " resolved_at=?, resolved_by=? WHERE id=?",
            (status, out_text, time.time(), by, int(rid)))
        await self.flush()
        return True

    # ------------------------------------------------ F3: 会话级防重记账
    def im_reply_seen(self, account_id: str, conversation_id: str,
                      msg_id: str) -> bool:
        """该入站消息在本会话里是否已被 AutoReplier 处理过 (跨重启防重)。"""
        mid = str(msg_id or "")
        cid = str(conversation_id or "")
        if not mid or not cid:
            return False
        row = self.query_one(
            "SELECT 1 AS hit FROM im_reply_log"
            " WHERE account_id=? AND conversation_id=? AND msg_id=? LIMIT 1",
            (account_id, cid, mid))
        return bool(row)

    def im_reply_watermark(self, account_id: str, conversation_id: str) -> float:
        """本会话已记账的最新入站消息 create_time (秒)。0 = 还没记过账。"""
        row = self.query_one(
            "SELECT MAX(in_create_time) AS t FROM im_reply_log"
            " WHERE account_id=? AND conversation_id=?",
            (account_id, str(conversation_id or "")))
        return float((row or {}).get("t") or 0.0)

    def im_reply_log(self, account_id: str,
                     limit: int = 100) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM im_reply_log WHERE account_id=?"
            " ORDER BY created_at DESC, msg_id DESC LIMIT ?",
            (account_id, int(limit)))
        return rows

    async def write_im_reply_log(self, row: Dict[str, Any]) -> None:
        await self.submit(
            "INSERT OR REPLACE INTO im_reply_log(account_id,conversation_id,"
            "msg_id,in_create_time,engine,text_hash,status,sent_at,created_at)"
            " VALUES(__PH__)",
            (row.get("account_id"), row.get("conversation_id"),
             row.get("msg_id"), row.get("in_create_time"),
             row.get("engine"), row.get("text_hash"),
             row.get("status") or "skipped", row.get("sent_at"),
             row.get("created_at") or time.time()))

    def im_backfill_conversation_ids(self, account_id: str) -> int:
        """用 im_conversations 的 short_id 映射回填消息缺失的 conversation_id。

        /v1/message/get_user_message 的文本消息体不带 conversation_id，
        只有 conversation_short_id；不回填的话按会话查询永远查不到这些消息。
        """
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE im_messages SET conversation_id = ("
                "  SELECT c.conversation_id FROM im_conversations c"
                "   WHERE c.account_id=im_messages.account_id"
                "     AND c.conversation_short_id=im_messages.conversation_short_id"
                ") WHERE account_id=? "
                "  AND (conversation_id IS NULL OR conversation_id='') "
                "  AND conversation_short_id IS NOT NULL",
                (account_id,))
            n = cur.rowcount
            self._conn.commit()
            cur.close()
            return int(n or 0)

    # ------------------------------------------------------------ 评论 AI
    def comment_ai_exists(self, account_id: str, cid: str) -> bool:
        row = self.query_one(
            "SELECT status, created_at FROM comment_ai_jobs "
            "WHERE account_id=? AND cid=? ORDER BY id DESC LIMIT 1",
            (account_id, str(cid or "")))
        if not row:
            return False
        # 发布失败不能永久占坑：等 10 分钟后允许重新尝试，
        # 否则用户重新登录/修复网络后这条评论永远被跳过。
        if str(row.get("status") or "") == "failed":
            try:
                return (time.time() - float(row.get("created_at") or 0)) < 600
            except Exception:
                return False
        return True

    def comment_ai_get(self, account_id: str, cid: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM comment_ai_jobs WHERE account_id=? AND cid=?",
            (account_id, str(cid or "")))

    def comment_ai_text_seen(self, account_id: str, aweme_id: str,
                             text: str) -> bool:
        """该作品下是否已经发过一模一样的回复（防自循环兜底）。"""
        t = str(text or "").strip()
        if not t:
            return False
        row = self.query_one(
            "SELECT 1 AS hit FROM comment_ai_jobs WHERE account_id=? "
            "AND aweme_id=? AND out_text=? AND status='sent' LIMIT 1",
            (account_id, str(aweme_id or ""), t))
        return bool(row)

    async def mark_comment_ai_bot_reply(self, account_id: str, aweme_id: str,
                                        bot_cid: str, *, parent_cid: Optional[str],
                                        root_cid: str, text: str,
                                        peer_uid: str = "") -> None:
        """把机器人自己发出的回复 cid 记入已处理表，避免下一轮自问自答。"""
        if not bot_cid:
            return
        now = time.time()
        await self.write_comment_ai({
            "account_id": account_id, "aweme_id": str(aweme_id or ""),
            "aweme_desc": "", "cid": str(bot_cid),
            "parent_cid": parent_cid, "root_cid": root_cid,
            "peer_uid": peer_uid or "", "peer_name": "碎米",
            "in_text": "", "out_text": text, "status": "sent",
            "reason": "bot_reply", "model": "", "error": None,
            "created_at": now, "sent_at": now,
        })

    async def write_comment_ai(self, row: Dict[str, Any]) -> None:
        now = time.time()
        await self.submit(
            "INSERT INTO comment_ai_jobs(account_id,aweme_id,aweme_desc,cid,"
            "parent_cid,root_cid,peer_uid,peer_name,in_text,out_text,status,"
            "reason,model,error,created_at,sent_at,resolved_at,resolved_by)"
            " VALUES(__PH__) "
            "ON CONFLICT(account_id,cid) DO UPDATE SET "
            "out_text=COALESCE(excluded.out_text,comment_ai_jobs.out_text),"
            "status=excluded.status,reason=excluded.reason,model=excluded.model,"
            "error=excluded.error,sent_at=COALESCE(excluded.sent_at,comment_ai_jobs.sent_at)",
            (row.get("account_id"), str(row.get("aweme_id") or ""),
             (row.get("aweme_desc") or "")[:300], str(row.get("cid") or ""),
             row.get("parent_cid"), row.get("root_cid"), row.get("peer_uid"),
             (row.get("peer_name") or "")[:80], (row.get("in_text") or "")[:2000],
             row.get("out_text"), row.get("status") or "pending",
             row.get("reason"), row.get("model"), row.get("error"),
             row.get("created_at") or now, row.get("sent_at"),
             row.get("resolved_at"), row.get("resolved_by")))
        await self.flush()

    def comment_ai_job(self, rid: int) -> Optional[Dict[str, Any]]:
        return self.query_one("SELECT * FROM comment_ai_jobs WHERE id=?", (int(rid),))

    def comment_ai_jobs(self, account_id: str, status: Optional[str] = None,
                        limit: int = 100) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM comment_ai_jobs WHERE account_id=?"
        args: List[Any] = [account_id]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        args.append(int(limit))
        return self.query(sql, tuple(args))

    def comment_ai_stats(self, account_id: str) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in self.query(
                "SELECT status, COUNT(*) n FROM comment_ai_jobs "
                "WHERE account_id=? GROUP BY status", (account_id,)):
            out[str(r["status"])] = int(r["n"])
        return out

    def comment_ai_sent_since(self, account_id: str, since: float) -> int:
        row = self.query_one(
            "SELECT COUNT(*) AS n FROM comment_ai_jobs WHERE account_id=? "
            "AND status='sent' AND COALESCE(sent_at, created_at)>=?",
            (account_id, float(since)))
        return int((row or {}).get("n") or 0)

    def comment_ai_peer_last(self, account_id: str, peer_uid: str) -> float:
        row = self.query_one(
            "SELECT MAX(COALESCE(sent_at, created_at)) AS t FROM comment_ai_jobs "
            "WHERE account_id=? AND peer_uid=? AND status='sent'",
            (account_id, str(peer_uid or "")))
        return float((row or {}).get("t") or 0.0)

    def claim_comment_ai(self, rid: int) -> bool:
        """SEC-20: 原子 CAS 认领一条待处理任务: 将 status 从 pending/draft 更新为 sending"""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE comment_ai_jobs SET status='sending' "
                "WHERE id=? AND status IN ('pending', 'draft')",
                (int(rid),)
            )
            self._conn.commit()
            affected = cur.rowcount
            try:
                cur.close()
            except Exception:
                pass
            return affected > 0

    async def resolve_comment_ai(self, rid: int, status: str,
                                 out_text: str = "", by: str = "api") -> bool:
        await self.submit(
            "UPDATE comment_ai_jobs SET status=?,"
            " out_text=COALESCE(NULLIF(?,''),out_text),"
            " resolved_at=?,resolved_by=? WHERE id=?",
            (status, out_text, time.time(), by, int(rid)))
        await self.flush()
        return True

    async def prune_comment_ai(self, days: int = 90) -> None:
        """清理过期审计记录；pending 永久保留供人工处理。"""
        cutoff = time.time() - max(1, int(days)) * 86400
        await self.submit(
            "DELETE FROM comment_ai_jobs WHERE created_at<? AND status<>'pending'",
            (cutoff,))
        await self.flush()

    def comment_ai_targets(self, account_id: str) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM comment_ai_targets WHERE account_id=? "
            "ORDER BY last_scan_at DESC", (account_id,))

    async def upsert_comment_ai_target(self, account_id: str, aweme_id: str,
                                       desc: str = "", enabled: bool = True,
                                       last_error: Optional[str] = None) -> None:
        await self.submit(
            "INSERT INTO comment_ai_targets(account_id,aweme_id,desc,enabled,"
            "last_scan_at,last_error) VALUES(__PH__) "
            "ON CONFLICT(account_id,aweme_id) DO UPDATE SET "
            "desc=excluded.desc,enabled=excluded.enabled,"
            "last_error=excluded.last_error",
            (account_id, str(aweme_id), (desc or "")[:300], int(bool(enabled)),
             time.time(), last_error))

    async def touch_comment_ai_target(self, account_id: str, aweme_id: str,
                                      error: Optional[str] = None) -> None:
        await self.submit(
            "UPDATE comment_ai_targets SET last_scan_at=?,last_error=? "
            "WHERE account_id=? AND aweme_id=?",
            (time.time(), error, account_id, str(aweme_id)))

    # ------------------------------------------------------------ AI Web 助手
    def ai_chat_session(self, user_key: str) -> Optional[Dict[str, Any]]:
        return self.query_one(
            "SELECT * FROM ai_chat_sessions WHERE user_key=?", (user_key,))

    def ai_chat_sessions(self, limit: int = 100) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM ai_chat_sessions ORDER BY updated_at DESC LIMIT ?",
            (int(limit),))

    async def ai_chat_touch(self, user_key: str, title: str = "") -> None:
        now = time.time()
        await self.submit(
            "INSERT INTO ai_chat_sessions(user_key,title,created_at,updated_at,"
            "message_count,reset_at) VALUES(__PH__) "
            "ON CONFLICT(user_key) DO UPDATE SET "
            "title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE ai_chat_sessions.title END,"
            "updated_at=excluded.updated_at,"
            "message_count=ai_chat_sessions.message_count+1",
            (user_key, (title or "")[:120], now, now, 1, None))
        await self.flush()

    async def ai_chat_append(self, user_key: str, role: str, content: str,
                             meta: Optional[Dict[str, Any]] = None) -> None:
        now = time.time()
        await self.submit(
            "INSERT INTO ai_chat_messages(user_key,role,content,meta,created_at,owner_id)"
            " VALUES(__PH__)",
            (user_key, role, content, json.dumps(meta or {}, ensure_ascii=False,
                                                 default=str), now,
             self._current_owner()))
        await self.flush()

    def ai_chat_messages(self, user_key: str, limit: int = 100) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM ai_chat_messages WHERE user_key=? "
            "ORDER BY id DESC LIMIT ?", (user_key, int(limit)))
        rows.reverse()
        return rows

    async def ai_chat_trim(self, user_key: str, keep: int = 200) -> None:
        """每个用户只保留最近 N 条消息，避免 Web 端历史无限增长。"""
        keep = max(10, int(keep))
        await self.submit(
            "DELETE FROM ai_chat_messages WHERE user_key=? AND id NOT IN ("
            " SELECT id FROM ai_chat_messages WHERE user_key=? "
            " ORDER BY id DESC LIMIT ?)",
            (user_key, user_key, keep))
        await self.flush()

    async def ai_chat_clear(self, user_key: str) -> int:
        row = self.query_one(
            "SELECT COUNT(*) n FROM ai_chat_messages WHERE user_key=?", (user_key,))
        await self.submit("DELETE FROM ai_chat_messages WHERE user_key=?", (user_key,))
        await self.submit("DELETE FROM ai_chat_sessions WHERE user_key=?", (user_key,))
        await self.flush()
        return int((row or {}).get("n") or 0)

    def ai_chat_stats(self) -> Dict[str, int]:
        s = self.query_one("SELECT COUNT(*) n FROM ai_chat_sessions") or {}
        m = self.query_one("SELECT COUNT(*) n FROM ai_chat_messages") or {}
        return {"sessions": int(s.get("n") or 0), "messages": int(m.get("n") or 0)}

    # ------------------------------------------------------------ 我的内容缓存
    async def my_content_upsert_many(self, account_id: str, kind: str,
                                     rows: List[Dict[str, Any]]) -> int:
        now = time.time()
        n = 0
        for r in rows or []:
            iid = str(r.get("aweme_id") or r.get("item_id") or "")
            if not iid:
                continue
            await self.submit(
                "INSERT INTO my_content(account_id,kind,item_id,title,payload,"
                "updated_at) VALUES(__PH__) "
                "ON CONFLICT(account_id,kind,item_id) DO UPDATE SET "
                "title=excluded.title,payload=excluded.payload,"
                "updated_at=excluded.updated_at",
                (account_id, kind, iid, str(r.get("desc") or r.get("title") or "")[:300],
                 json.dumps(r, ensure_ascii=False, default=str)[:200000], now))
            n += 1
        if n:
            await self.flush()
        return n

    def my_content_list(self, account_id: str, kind: str,
                        limit: int = 200) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT payload FROM my_content WHERE account_id=? AND kind=? "
            "ORDER BY updated_at DESC LIMIT ?", (account_id, kind, int(limit)))
        out = []
        for r in rows:
            try:
                out.append(json.loads(r["payload"]))
            except Exception:
                pass
        return out

    async def my_content_clear(self, account_id: str, kind: Optional[str] = None) -> None:
        if kind:
            await self.submit("DELETE FROM my_content WHERE account_id=? AND kind=?",
                              (account_id, kind))
        else:
            await self.submit("DELETE FROM my_content WHERE account_id=?", (account_id,))

    def _current_owner(self) -> Optional[str]:
        """当前租户的 owner_id (写入新列用)。无租户上下文时返回 None。"""
        scope = self.tenant_scope
        if scope is None:
            return None
        return scope.owner_id

    # ------------------------------------------------------------ 本地资料库
    def library_upsert_sync(self, kind: str, item_id: str, title: str,
                            payload: Any, source: str = "",
                            platform: str = "douyin") -> None:
        """同步写入（供 sync def 路由用，走同一把锁）。"""
        now = time.time()
        plat = (str(platform or "").strip().lower()) or "douyin"
        sql = ("INSERT INTO library_items(kind,item_id,title,payload,source,"
               "owner_id,platform,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
               "ON CONFLICT(owner_id,kind,item_id) DO UPDATE SET "
               "title=excluded.title,payload=excluded.payload,"
               "source=excluded.source,platform=excluded.platform,"
               "updated_at=excluded.updated_at")
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(sql, (kind, str(item_id), title or "",
                              json.dumps(payload, ensure_ascii=False,
                                         default=str)[:200000],
                              source, self._current_owner(), plat, now, now))
            self._conn.commit()
            cur.close()

    async def library_upsert(self, kind: str, item_id: str, title: str,
                             payload: Any, source: str = "",
                             platform: str = "douyin") -> None:
        """按 (owner_id,kind,item_id) 幂等写入；同一作品重复解析只更新时间。"""
        now = time.time()
        plat = (str(platform or "").strip().lower()) or "douyin"
        await self.submit(
            "INSERT INTO library_items(kind,item_id,title,payload,source,"
            "owner_id,platform,created_at,updated_at) VALUES(__PH__) "
            "ON CONFLICT(owner_id,kind,item_id) DO UPDATE SET "
            "title=excluded.title,payload=excluded.payload,"
            "source=excluded.source,platform=excluded.platform,"
            "updated_at=excluded.updated_at",
            (kind, str(item_id), title or "",
             json.dumps(payload, ensure_ascii=False, default=str)[:200000],
             source, self._current_owner(), plat, now, now))

    async def library_upsert_many(self, kind: str, rows: List[Dict[str, Any]],
                                  source: str = "",
                                  platform: str = "douyin") -> int:
        n = 0
        for r in rows or []:
            iid = str(r.get("item_id") or r.get("aweme_id") or r.get("sec_uid")
                      or r.get("mix_id") or "")
            if not iid:
                continue
            row_plat = str(r.get("platform") or platform or "douyin")
            await self.library_upsert(kind, iid, str(r.get("title") or ""),
                                      r.get("payload") or r, source,
                                      platform=row_plat)
            n += 1
        return n

    def library_list(self, kind: Optional[str] = None, q: Optional[str] = None,
                     limit: int = 100, offset: int = 0,
                     since: Optional[float] = None,
                     user: Optional[str] = None,
                     platform: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM library_items"
        where, args = [], []
        if kind:
            where.append("kind=?")
            args.append(kind)
        if q:
            where.append("(title LIKE ? OR item_id LIKE ?)")
            args += ["%" + q + "%", "%" + q + "%"]
        if since:
            where.append("updated_at>=?")
            args.append(float(since))
        if user:
            where.append("(payload LIKE ? OR item_id=?)")
            args += ["%" + user + "%", user]
        plat = (str(platform).strip().lower()) if platform is not None else ""
        if plat and plat != "all":
            where.append("platform=?")
            args.append(plat)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC LIMIT ? OFFSET ?"
        args += [max(1, min(int(limit), 1000)), max(0, int(offset))]
        rows = self.query(sql, tuple(args))
        for r in rows:
            try:
                r["payload"] = json.loads(r["payload"])
            except Exception:
                pass
            if not r.get("platform"):
                r["platform"] = "douyin"
        return rows

    def library_count(self, kind: Optional[str] = None, q: Optional[str] = None,
                      since: Optional[float] = None,
                      user: Optional[str] = None,
                      platform: Optional[str] = None) -> int:
        sql = "SELECT COUNT(*) c FROM library_items"
        where, args = [], []
        if kind:
            where.append("kind=?")
            args.append(kind)
        if q:
            where.append("(title LIKE ? OR item_id LIKE ?)")
            args += ["%" + q + "%", "%" + q + "%"]
        if since:
            where.append("updated_at>=?")
            args.append(float(since))
        if user:
            where.append("(payload LIKE ? OR item_id=?)")
            args += ["%" + user + "%", user]
        plat = (str(platform).strip().lower()) if platform is not None else ""
        if plat and plat != "all":
            where.append("platform=?")
            args.append(plat)
        if where:
            sql += " WHERE " + " AND ".join(where)
        row = self.query_one(sql, tuple(args))
        return int((row or {}).get("c") or 0)

    def library_get(self, rid: int) -> Optional[Dict[str, Any]]:
        r = self.query_one("SELECT * FROM library_items WHERE id=?", (int(rid),))
        if r:
            try:
                r["payload"] = json.loads(r["payload"])
            except Exception:
                pass
        return r

    def library_stats(self) -> Dict[str, Any]:
        by = {}
        for r in self.query(
                "SELECT kind, COUNT(*) n FROM library_items GROUP BY kind"):
            by[str(r["kind"])] = int(r["n"])
        total = sum(by.values())
        return {"total": total, "by_kind": by,
                "db_path": self.path,
                "db_bytes": os.path.getsize(self.path) if os.path.exists(self.path) else 0}

    async def library_delete(self, rid: int) -> bool:
        scope = self.tenant_scope
        if scope is not None and not scope.is_admin:
            oid = (scope.owner_id or "").strip()
            if not oid:
                return False
            # 先确认该行归属当前租户再删，禁止越权删除他人资料库记录
            row = self.query_one(
                "SELECT id FROM library_items WHERE id=? AND owner_id=?",
                (int(rid), oid),
            )
            if not row:
                return False
            await self.submit(
                "DELETE FROM library_items WHERE id=? AND owner_id=?",
                (int(rid), oid),
            )
            return True
        await self.submit("DELETE FROM library_items WHERE id=?", (int(rid),))
        return True

    async def library_delete_many(self, ids: List[int]) -> int:
        """批量删除（任务 9：点选删除）。非法 id 静默忽略；非管理员严格限定本租户 owner_id。"""
        good: List[int] = []
        for i in ids:
            try:
                good.append(int(i))
            except (TypeError, ValueError):
                continue
        if not good:
            return 0
        scope = self.tenant_scope
        n = len(good)
        ph = ",".join("?" * n)
        if scope is not None and not scope.is_admin:
            oid = (scope.owner_id or "").strip()
            if not oid:
                return 0
            own_rows = self.query(
                "SELECT id FROM library_items WHERE id IN (%s) AND owner_id=?" % ph,
                tuple(good) + (oid,),
            )
            own_ids = [int(r["id"]) for r in own_rows]
            if not own_ids:
                return 0
            ph2 = ",".join("?" * len(own_ids))
            await self.submit(
                "DELETE FROM library_items WHERE id IN (%s) AND owner_id=?" % ph2,
                tuple(own_ids) + (oid,),
            )
            await self.log_event("library.delete_many",
                                 {"ids": len(own_ids), "first": own_ids[:20], "owner_id": oid})
            return len(own_ids)
        await self.submit(
            "DELETE FROM library_items WHERE id IN (%s)" % ph,
            tuple(good))
        # 审计: 谁在什么时间清掉了哪些记录必须可回溯
        await self.log_event("library.delete_many",
                             {"ids": n, "first": good[:20]})
        return n

    async def library_clear(self, kind: Optional[str] = None) -> None:
        scope = self.tenant_scope
        if scope is not None and not scope.is_admin:
            oid = (scope.owner_id or "").strip()
            if not oid:
                return
            if kind:
                await self.submit(
                    "DELETE FROM library_items WHERE kind=? AND owner_id=?",
                    (kind, oid),
                )
            else:
                await self.submit(
                    "DELETE FROM library_items WHERE owner_id=?",
                    (oid,),
                )
            await self.log_event("library.clear", {"kind": kind or "", "owner_id": oid})
            return
        if kind:
            await self.submit("DELETE FROM library_items WHERE kind=?", (kind,))
        else:
            await self.submit("DELETE FROM library_items", ())
        await self.log_event("library.clear", {"kind": kind or ""})

    # ------------------------------------------------------ 用户批量采集任务快照
    _UB_TASK_FIELDS = (
        "task_id", "batch_id", "account_id", "target", "sec_uid", "nickname",
        "display_id", "state", "posts_state", "fav_state", "mix_state",
        "posts_count", "fav_count", "mix_count", "posts_claimed", "posts_diff",
        "posts_limit_hit", "over_claimed", "mix_truncated", "err_posts",
        "err_fav", "err_mix", "err", "started_at", "finished_at", "elapsed_ms",
        "created_at", "updated_at")

    def user_batch_put(self, task: Dict[str, Any],
                       items: Optional[Dict[str, List[str]]] = None
                       ) -> Dict[str, Any]:
        """原子写任务快照与三类明细集合。

        - ``started_at`` 首次写入后不再覆盖；
        - ``finished_at`` 只在首次进入终态时落值, 已非空则不覆盖；
        - 同一 ``(task_id, kind)`` 的明细整体替换, 不做增量合并；
        - 单次 commit, 明细写失败整体回滚。
        """
        tid = str(task.get("task_id") or "").strip()
        if not tid:
            return {"ok": False, "conflict": False, "row": {}, "reason": "task_id 不能为空"}
        now = time.time()
        state = str(task.get("state") or "running")
        terminal = state in ("done", "partial", "failed")
        fin = task.get("finished_at")
        fin = float(fin) if fin is not None else (now if terminal else None)
        row: Dict[str, Any] = {c: task.get(c) for c in self._UB_TASK_FIELDS}
        row.update({
            "task_id": tid,
            "batch_id": str(task.get("batch_id") or ""),
            "account_id": str(task.get("account_id") or ""),
            "target": str(task.get("target") or ""),
            "state": state,
            "posts_limit_hit": int(bool(task.get("posts_limit_hit"))),
            "over_claimed": int(bool(task.get("over_claimed"))),
            "mix_truncated": int(bool(task.get("mix_truncated"))),
            "started_at": float(task.get("started_at") or now),
            "finished_at": fin,
            "created_at": float(task.get("created_at") or now),
            "updated_at": now,
        })
        cols = self._UB_TASK_FIELDS
        set_cols = [c for c in cols
                    if c not in ("task_id", "started_at", "finished_at", "created_at")]
        assign = ",".join("%s=excluded.%s" % (c, c) for c in set_cols)
        assign += (",finished_at=COALESCE(user_batch_tasks.finished_at,"
                   "excluded.finished_at)")
        sql = ("INSERT INTO user_batch_tasks(%s) VALUES(%s) "
               "ON CONFLICT(task_id) DO UPDATE SET %s"
               % (",".join(cols), ",".join("?" * len(cols)), assign))
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute(
                    "SELECT account_id,batch_id,started_at,finished_at "
                    "FROM user_batch_tasks WHERE task_id=?", (tid,))
                old = cur.fetchone()
                if old is not None:
                    old_acc = str(old[0] or "")
                    old_batch = str(old[1] or "")
                    if (old_acc and row["account_id"] and old_acc != row["account_id"]) \
                            or (old_batch and row["batch_id"] and old_batch != row["batch_id"]):
                        return {"ok": False, "conflict": True, "row": {},
                                "reason": "task_id 已被其他账号或批次占用"}
                    row["started_at"] = float(old[2] or row["started_at"])
                    if old[3]:
                        row["finished_at"] = float(old[3])
                cur.execute(sql, tuple(row[c] for c in cols))
                for kind, ids in (items or {}).items():
                    if kind not in ("post", "favorite", "mix"):
                        continue
                    cur.execute("DELETE FROM user_batch_results "
                                "WHERE task_id=? AND kind=?", (tid, kind))
                    for pos, iid in enumerate(ids or []):
                        iid = str(iid or "").strip()
                        if not iid:
                            continue
                        cur.execute(
                            "INSERT OR IGNORE INTO user_batch_results"
                            "(task_id,kind,item_id,position,created_at,owner_id) "
                            "VALUES(?,?,?,?,?,?)",
                            (tid, kind, iid, pos, now, self._current_owner()))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                cur.close()
        return {"ok": True, "conflict": False, "row": row}

    def user_batch_tasks_list(self, account_id: Optional[str] = None,
                              task_id: str = "", sec_uid: str = "",
                              batch_id: str = "", hours: float = 0.0,
                              states: Optional[List[str]] = None,
                              limit: int = 100,
                              offset: int = 0) -> Dict[str, Any]:
        """结果列表查询: 仅终态入列, 时间窗只作用于 finished_at。"""
        good = [s for s in (states or []) if s in ("done", "partial", "failed")]
        if not good:
            good = ["done", "partial", "failed"]
        where = ["state IN (%s)" % ",".join("?" * len(good))]
        args: List[Any] = list(good)
        if account_id is not None:
            where.append("account_id=?")
            args.append(str(account_id))
        if task_id:
            where.append("task_id=?")
            args.append(str(task_id))
        if sec_uid:
            where.append("sec_uid=?")
            args.append(str(sec_uid))
        if batch_id:
            where.append("batch_id=?")
            args.append(str(batch_id))
        cut = 0.0
        if hours and hours > 0:
            cut = time.time() - float(hours) * 3600.0
            where.append("finished_at IS NOT NULL AND finished_at>=?")
            args.append(cut)
        cond = " AND ".join(where)
        total = int((self.query_one(
            "SELECT COUNT(*) c FROM user_batch_tasks WHERE " + cond,
            tuple(args)) or {}).get("c") or 0)
        rows = self.query(
            "SELECT %s FROM user_batch_tasks WHERE %s "
            "ORDER BY finished_at DESC, task_id ASC LIMIT ? OFFSET ?"
            % (",".join(self._UB_TASK_FIELDS), cond),
            tuple(args) + (int(limit), int(offset)))
        rw = ["state IN ('pending','running')"]
        rargs: List[Any] = []
        if account_id is not None:
            rw.append("account_id=?")
            rargs.append(str(account_id))
        if cut:
            rw.append("created_at>=?")
            rargs.append(cut)
        running = int((self.query_one(
            "SELECT COUNT(*) c FROM user_batch_tasks WHERE " + " AND ".join(rw),
            tuple(rargs)) or {}).get("c") or 0)
        return {"rows": [self._ub_row(r) for r in rows], "total": total,
                "running_excluded": running}

    def user_batch_task_get(self, task_id: str) -> Optional[Dict[str, Any]]:
        """按 task_id 取单条快照（不判账号, 便于区分 403 与 404）。"""
        r = self.query_one(
            "SELECT %s FROM user_batch_tasks WHERE task_id=?"
            % ",".join(self._UB_TASK_FIELDS), (str(task_id),))
        return self._ub_row(r) if r else None

    def user_batch_items(self, task_id: str, kind: str,
                         limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        """明细读取: 按 position 升序, 左连 library_items 取正文。"""
        lk = {"post": "post", "favorite": "favorite", "mix": "mix"}[kind]
        base = ("FROM user_batch_results r "
                "LEFT JOIN library_items li ON li.kind=? AND li.item_id=r.item_id "
                "WHERE r.task_id=? AND r.kind=?")
        total = int((self.query_one("SELECT COUNT(*) c " + base,
                                    (lk, str(task_id), kind)) or {}).get("c") or 0)
        missing = int((self.query_one(
            "SELECT COUNT(*) c " + base + " AND li.item_id IS NULL",
            (lk, str(task_id), kind)) or {}).get("c") or 0)
        rows = self.query(
            "SELECT r.item_id AS item_id, li.title AS title, li.payload AS payload "
            + base + " ORDER BY r.position ASC LIMIT ? OFFSET ?",
            (lk, str(task_id), kind, int(limit), int(offset)))
        items = []
        for r in rows:
            payload = None
            miss = True
            if r.get("payload"):
                try:
                    payload = json.loads(str(r["payload"]))
                    miss = payload is None
                except Exception:                        # noqa: BLE001
                    miss = True
            items.append({"item_id": str(r.get("item_id") or ""),
                          "title": r.get("title"),
                          "payload": payload,
                          "payload_missing": bool(miss)})
        return {"items": items, "total": total, "missing": missing}

    def user_batch_legacy_scan(self, limit: int = 100) -> List[Dict[str, Any]]:
        """存量 user_batch 数据派生视图: 三态 unknown、差额 not_comparable。

        仅用于新表为空时的降级展示, 计数为下界（可能被 /parse 覆盖 source）。
        """
        rows = self.query(
            "SELECT item_id, payload, updated_at FROM library_items "
            "WHERE kind='user' AND source='user_batch' "
            "ORDER BY updated_at DESC LIMIT ?", (int(limit),))
        out: List[Dict[str, Any]] = []
        for r in rows:
            su = str(r.get("item_id") or "")
            if not su:
                continue
            ts = float(r.get("updated_at") or 0.0)
            claimed = None
            if r.get("payload"):
                try:
                    obj = json.loads(str(r["payload"]))
                    if isinstance(obj, dict):
                        claimed = obj.get("aweme_count")
                except Exception:                        # noqa: BLE001
                    claimed = None
            counts = {}
            for kind in ("post", "favorite", "mix"):
                counts[kind] = int((self.query_one(
                    "SELECT COUNT(*) c FROM library_items "
                    "WHERE kind=? AND source='user_batch' AND payload LIKE ?",
                    (kind, '%' + su + '%')) or {}).get("c") or 0)
            out.append({
                "task_id": "legacy:%s:%d" % (su, int(ts)),
                "batch_id": "",
                "target": su,
                "sec_uid": su,
                "nickname": None,
                "display_id": None,
                "state": "done",
                "posts_state": "unknown",
                "fav_state": "unknown",
                "mix_state": "unknown",
                "posts_count": counts["post"],
                "fav_count": counts["favorite"],
                "mix_count": counts["mix"],
                "posts_claimed": int(claimed) if isinstance(claimed, (int, float)) else None,
                "posts_diff": "not_comparable",
                "posts_limit_hit": False,
                "over_claimed": False,
                "mix_truncated": False,
                "err_posts": None,
                "err_fav": None,
                "err_mix": None,
                "err": None,
                "elapsed_ms": None,
                "started_at": ts,
                "finished_at": ts,
                "legacy": True,
                "legacy_note": "存量派生: 计数为下界, 时间取最后写入时刻",
            })
        return out

    @staticmethod
    def _ub_row(r: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """把 DDL 行转成对外规范化结构（布尔位转 bool）。"""
        if not r:
            return {}
        out = dict(r)
        for c in ("posts_limit_hit", "over_claimed", "mix_truncated"):
            out[c] = bool(out.get(c))
        out.setdefault("legacy", False)
        return out

    # ---------------------------------------------------------------- 聚合
    def rollup_room_1m(self, since_ts: Optional[float] = None) -> int:
        """把 room_samples 聚合成 1 分钟桶。同步, 由定时任务调用。"""
        where = "WHERE ts >= ?" if since_ts else ""
        args = (since_ts,) if since_ts else ()
        sql = f"""
        INSERT OR REPLACE INTO room_1m
            (account_id,room_id,bucket,online_avg,online_max,online_min,
             online_samples,danmaku_total,danmaku_speech,unique_speakers)
        SELECT account_id,
               room_id,
               CAST(ts/60 AS INTEGER)*60 AS bucket,
               AVG(online_user_count), MAX(online_user_count), MIN(online_user_count),
               COUNT(*),
               SUM(COALESCE(danmaku_total,0)), SUM(COALESCE(danmaku_speech,0)),
               MAX(COALESCE(unique_speakers,0))
        FROM room_samples {where}
        GROUP BY account_id, room_id, bucket
        """
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(sql, args)
            self._conn.commit()
            n = cur.rowcount
            cur.close()
            return n

    def prune(self, raw_days: int = 30) -> Dict[str, int]:
        """原始数据保留 raw_days 天; room_1m 保留 365 天; event_log 保留 raw_days*3 天。"""
        now = time.time()
        cut_raw = now - raw_days * 86400
        cut_agg = now - 365 * 86400
        cut_event = now - (raw_days * 3) * 86400
        with self._lock:
            cur = self._conn.cursor()
            out = {}
            for tbl, col, cut in (("room_samples", "ts", cut_raw),
                                  ("danmaku", "ts", cut_raw),
                                  ("gift_events", "ts", cut_raw),
                                  ("event_log", "ts", cut_event),
                                  ("room_1m", "bucket", cut_agg)):
                assert cut <= now, f"cut timestamp {cut} cannot be in the future (now={now})"
                cur.execute(f"DELETE FROM {tbl} WHERE {col} < ?", (cut,))
                out[tbl] = cur.rowcount
            assert cut_raw <= now
            cur.execute("DELETE FROM aweme_stats WHERE collected_at < ?", (cut_raw,))
            out["aweme_stats"] = cur.rowcount
            self._conn.commit()
            cur.close()
            return out

    def table_counts(self) -> Dict[str, int]:
        tabs = [r["name"] for r in self.query(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {t: (self.query_one(f"SELECT COUNT(*) c FROM {t}") or {}).get("c", 0)
                for t in tabs}

    def disk_bytes(self) -> int:
        tot = 0
        for suffix in ("", "-wal", "-shm"):
            p = self.path + suffix
            if os.path.exists(p):
                tot += os.path.getsize(p)
        return tot


    # ------------------------------------------------- 商业推广与自营商品
    def _seed_default_ads_and_products(self) -> None:
        """首次初始化时植入高质感官方预留广告位与推荐自营商品种子数据。"""
        now = time.time()
        try:
            with self._lock:
                ad_count = (self.query_one("SELECT COUNT(*) AS c FROM ad_slots") or {}).get("c", 0)
                if ad_count == 0:
                    default_ads = [
                        (
                            "promote_hero_banner",
                            "✨ 站长精选推荐 · 优质商业合作与自营优品专区",
                            "精选源头供应链深度对接，提供直播选品、品牌推广与私域电商合作支持",
                            "官方合作",
                            "https://images.unsplash.com/photo-1607082348824-0a96f2a4b9da?w=1200&q=80",
                            "https://www.douyin.com",
                            "商务合作与咨询 ↗",
                            1,
                            0,
                            now,
                        ),
                        (
                            "cart_top_banner",
                            "🔥 站长自营品质选品直供 · 源头品质保障直达",
                            "精选高口碑源头好货，全链路把控，点击查看全部自营优选商品",
                            "站长主推",
                            "https://images.unsplash.com/photo-1472851294608-062f824d29cc?w=1200&q=80",
                            "#/promote",
                            "进入自营大厅 ↗",
                            1,
                            1,
                            now,
                        ),
                    ]
                    self._conn.executemany(
                        "INSERT OR IGNORE INTO ad_slots(slot_id, title, subtitle, badge, image_url, link_url, button_text, enabled, sort_order, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        default_ads,
                    )
                    self._conn.commit()

                prod_count = (self.query_one("SELECT COUNT(*) AS c FROM self_products") or {}).get("c", 0)
                if prod_count == 0:
                    default_prods = [
                        (
                            "",
                            "【官方自营】抖音爆款多功能无线领夹麦克风 (降噪收音/低延迟)",
                            "直播带货必备 · DSP芯片深度主动降噪 · 20米稳定低延迟传输 · 苹果/安卓Type-C即插即用",
                            129.00,
                            299.00,
                            "已售 1.2万+ 件",
                            "https://images.unsplash.com/photo-1590658268037-6bf12165a8df?w=600&q=80",
                            '["https://images.unsplash.com/photo-1590658268037-6bf12165a8df?w=800&q=80","https://images.unsplash.com/photo-1583394838336-acd977736f90?w=800&q=80"]',
                            "创作者智造自营店",
                            "https://haohuo.jinritemai.com",
                            "👑 站长自营",
                            "数码配件",
                            "正常在售",
                            1,
                            1,
                            0,
                            now,
                            now,
                        ),
                        (
                            "",
                            "【站长主推】4K高清超低延迟桌面直播专业补光灯 (双色温/柔光护眼)",
                            "主播级面光神器 · 360°旋转云台 · 无极亮度与冷暖色温调节 · 柔光不刺眼",
                            189.00,
                            358.00,
                            "已售 8600+ 件",
                            "https://images.unsplash.com/photo-1516035069371-29a1b244cc32?w=600&q=80",
                            '["https://images.unsplash.com/photo-1516035069371-29a1b244cc32?w=800&q=80"]',
                            "创作者智造自营店",
                            "https://haohuo.jinritemai.com",
                            "⭐ 自有主推",
                            "直播设备",
                            "正常在售",
                            1,
                            1,
                            1,
                            now,
                            now,
                        ),
                        (
                            "",
                            "【独家首发】短视频爆款运营与脚本带货实操宝典 (精装全彩实战版)",
                            "千万级带货操盘手核心沉淀 · 100+爆款视频脚本拆解与公式 · 新手起号实操指南",
                            49.90,
                            99.00,
                            "已售 2.5万+ 件",
                            "https://images.unsplash.com/photo-1544716278-ca5e3f4abd8c?w=600&q=80",
                            '["https://images.unsplash.com/photo-1544716278-ca5e3f4abd8c?w=800&q=80"]',
                            "创作者学堂自营",
                            "https://haohuo.jinritemai.com",
                            "🔥 独家货源",
                            "知识实物",
                            "正常在售",
                            1,
                            1,
                            2,
                            now,
                            now,
                        ),
                    ]
                    self._conn.executemany(
                        "INSERT INTO self_products(account_id, title, highlight, price_yuan, original_price, sales_text, cover, images_json, shop_name, detail_url, tier_tag, category, stock_state, is_pinned, enabled, sort_order, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        default_prods,
                    )
                    self._conn.commit()
        except Exception as e:
            log.warning("seed_default_ads_and_products error: %s", e)

    def list_ad_slots(self, enabled_only: bool = False) -> List[Dict[str, Any]]:
        if enabled_only:
            return self.query("SELECT * FROM ad_slots WHERE enabled=1 ORDER BY sort_order ASC, updated_at DESC")
        return self.query("SELECT * FROM ad_slots ORDER BY sort_order ASC, updated_at DESC")

    def get_ad_slot(self, slot_id: str) -> Optional[Dict[str, Any]]:
        return self.query_one("SELECT * FROM ad_slots WHERE slot_id=?", (slot_id,))

    def upsert_ad_slot(self, slot_id: str, title: str, subtitle: str = "",
                        badge: str = "商业推广", image_url: str = "",
                        link_url: str = "", button_text: str = "了解详情 ↗",
                        enabled: int = 1, sort_order: int = 0) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO ad_slots(slot_id, title, subtitle, badge, image_url, link_url, button_text, enabled, sort_order, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(slot_id) DO UPDATE SET "
                "title=excluded.title, subtitle=excluded.subtitle, badge=excluded.badge, "
                "image_url=excluded.image_url, link_url=excluded.link_url, "
                "button_text=excluded.button_text, enabled=excluded.enabled, "
                "sort_order=excluded.sort_order, updated_at=excluded.updated_at",
                (slot_id, title, subtitle, badge, image_url, link_url, button_text, int(enabled), int(sort_order), now)
            )
            self._conn.commit()

    def delete_ad_slot(self, slot_id: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM ad_slots WHERE slot_id=?", (slot_id,))
            n = cur.rowcount
            self._conn.commit()
        return int(n)

    def list_self_products(self, enabled_only: bool = False,
                           category: Optional[str] = None,
                           search: Optional[str] = None,
                           limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        conditions = []
        args: List[Any] = []
        if enabled_only:
            conditions.append("enabled = 1")
        if category and category != "all" and category != "全部":
            conditions.append("category = ?")
            args.append(category)
        if search and search.strip():
            kw = f"%{search.strip()}%"
            conditions.append("(title LIKE ? OR highlight LIKE ? OR shop_name LIKE ?)")
            args.extend([kw, kw, kw])
        where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        sql = (
            f"SELECT * FROM self_products {where_clause} "
            f"ORDER BY is_pinned DESC, sort_order ASC, id DESC LIMIT ? OFFSET ?"
        )
        args.extend([limit, offset])
        return self.query(sql, tuple(args))

    def count_self_products(self, enabled_only: bool = False,
                            category: Optional[str] = None,
                            search: Optional[str] = None) -> int:
        conditions = []
        args: List[Any] = []
        if enabled_only:
            conditions.append("enabled = 1")
        if category and category != "all" and category != "全部":
            conditions.append("category = ?")
            args.append(category)
        if search and search.strip():
            kw = f"%{search.strip()}%"
            conditions.append("(title LIKE ? OR highlight LIKE ? OR shop_name LIKE ?)")
            args.extend([kw, kw, kw])
        where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        sql = f"SELECT COUNT(*) AS c FROM self_products {where_clause}"
        row = self.query_one(sql, tuple(args))
        return int(row["c"]) if row else 0

    def get_self_product(self, product_id: int) -> Optional[Dict[str, Any]]:
        return self.query_one("SELECT * FROM self_products WHERE id=?", (product_id,))

    def get_mall_config(self) -> Dict[str, Any]:
        default_cfg = {
            "mall_enabled": True,
            "contact_tg": "@suimigg",
            "contact_tg_url": "https://t.me/suimigg",
            "contact_qr": "/tg_suimigg_qr.jpg",
            "show_cart_banner": True,
            "show_hero_banner": True,
            "notice": "",
        }
        val = self.get_setting("mall.config", None)
        if isinstance(val, dict):
            default_cfg.update(val)
        return default_cfg

    def set_mall_config(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        cur = self.get_mall_config()
        cur.update(cfg)
        now = time.time()
        val_json = json.dumps(cur, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                ("mall.config", val_json, now, "admin")
            )
            self._conn.commit()
        return cur

    def upsert_self_product(self, p: Dict[str, Any]) -> int:
        now = time.time()
        pid = p.get("id")
        title = str(p.get("title") or "").strip()
        highlight = str(p.get("highlight") or "").strip()
        price_yuan = float(p.get("price_yuan") or 0.0)
        original_price = float(p.get("original_price") or 0.0)
        sales_text = str(p.get("sales_text") or "").strip()
        cover = str(p.get("cover") or "").strip()
        images_json = p.get("images_json")
        if isinstance(images_json, list):
            images_json = json.dumps(images_json, ensure_ascii=False)
        elif not images_json:
            images_json = "[]"
        shop_name = str(p.get("shop_name") or "自营品质选品").strip()
        detail_url = str(p.get("detail_url") or "").strip()
        tier_tag = str(p.get("tier_tag") or "👑 站长自营").strip()
        category = str(p.get("category") or "数码配件").strip()
        stock_state = str(p.get("stock_state") or "正常在售").strip()
        is_pinned = 1 if p.get("is_pinned") else 0
        enabled = 1 if p.get("enabled", 1) else 0
        sort_order = int(p.get("sort_order") or 0)
        account_id = str(p.get("account_id") or "").strip()
        delivery_type = str(p.get("delivery_type") or "express").strip()
        delivery_note = str(p.get("delivery_note") or "").strip()
        platform = str(p.get("platform") or "Telegram私域").strip()
        contact_tg = str(p.get("contact_tg") or "@suimigg").strip()

        with self._lock:
            if pid:
                self._conn.execute(
                    "UPDATE self_products SET account_id=?, title=?, highlight=?, price_yuan=?, "
                    "original_price=?, sales_text=?, cover=?, images_json=?, shop_name=?, detail_url=?, "
                    "tier_tag=?, category=?, stock_state=?, is_pinned=?, enabled=?, sort_order=?, "
                    "delivery_type=?, delivery_note=?, platform=?, contact_tg=?, updated_at=? "
                    "WHERE id=?",
                    (account_id, title, highlight, price_yuan, original_price, sales_text, cover,
                     images_json, shop_name, detail_url, tier_tag, category, stock_state,
                     is_pinned, enabled, sort_order, delivery_type, delivery_note, platform, contact_tg, now, pid)
                )
                self._conn.commit()
                return int(pid)
            else:
                cur = self._conn.execute(
                    "INSERT INTO self_products(account_id, title, highlight, price_yuan, original_price, "
                    "sales_text, cover, images_json, shop_name, detail_url, tier_tag, category, "
                    "stock_state, is_pinned, enabled, sort_order, delivery_type, delivery_note, platform, contact_tg, "
                    "created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (account_id, title, highlight, price_yuan, original_price, sales_text, cover,
                     images_json, shop_name, detail_url, tier_tag, category, stock_state,
                     is_pinned, enabled, sort_order, delivery_type, delivery_note, platform, contact_tg, now, now)
                )
                new_id = cur.lastrowid
                self._conn.commit()
                return int(new_id)

    def delete_self_product(self, product_id: int) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM self_products WHERE id=?", (product_id,))
            n = cur.rowcount
            self._conn.commit()
        return int(n)

    # ------------------------------------------------- 通用单写封装 & 获客线索辅助
    async def execute_write(self, sql: str, args: Sequence[Any] = ()) -> None:
        """通用异步写操作：投递单写队列并立即刷盘。"""
        await self.submit(sql, tuple(args or ()))
        await self.flush()

    def lead_context_for_peer(self, account_id: str, peer_uid: str = "",
                              peer_sec_uid: str = "") -> Optional[Dict[str, Any]]:
        """按 peer_uid / peer_sec_uid 查询最近一条获客线索上下文（供私信跟进联动）。"""
        aid = str(account_id or "").strip()
        puid = str(peer_uid or "").strip()
        psec = str(peer_sec_uid or "").strip()
        if not aid or (not puid and not psec):
            return None
        conds: List[str] = []
        args: List[Any] = [aid]
        if puid:
            conds.append("c.peer_uid=?")
            args.append(puid)
        if psec:
            conds.append("c.peer_sec_uid=?")
            args.append(psec)
        row = self.query_one(
            "SELECT c.*, g.name AS campaign_name, g.industry AS campaign_industry, "
            "g.profile_hook AS campaign_profile_hook, g.reply_style AS campaign_reply_style, "
            "g.topic AS campaign_topic "
            "FROM lead_captures c "
            "LEFT JOIN lead_campaigns g ON g.id = c.campaign_id "
            "WHERE c.account_id=? AND (" + " OR ".join(conds) + ") "
            "ORDER BY c.created_at DESC, c.id DESC LIMIT 1",
            tuple(args),
        )
        if not row:
            return None
        try:
            row["matched_keywords"] = json.loads(row.get("matched_keywords_json") or "[]")
        except Exception:
            row["matched_keywords"] = []
        return row

    async def lead_mark_dm_inbound(self, account_id: str, peer_uid: str = "",
                                     conversation_id: str = "",
                                     peer_sec_uid: str = "",
                                     dm_conversation_id: str = "") -> int:
        """评论区触达用户进线私信后，关联会话 ID 并更新状态为 dm_inbound。"""
        aid = str(account_id or "").strip()
        puid = str(peer_uid or "").strip()
        psec = str(peer_sec_uid or "").strip()
        cid = str(conversation_id or dm_conversation_id or "").strip()
        if not aid or (not puid and not psec):
            return 0
        conds: List[str] = []
        match_args: List[Any] = [aid]
        if puid:
            conds.append("peer_uid=?")
            match_args.append(puid)
        if psec:
            conds.append("peer_sec_uid=?")
            match_args.append(psec)
        where = "account_id=? AND (" + " OR ".join(conds) + ")"
        hits = self.query("SELECT id FROM lead_captures WHERE " + where, tuple(match_args))
        if not hits:
            return 0
        now = time.time()
        await self.execute_write(
            "UPDATE lead_captures SET "
            "dm_conversation_id=CASE WHEN ?<>'' THEN ? ELSE dm_conversation_id END, "
            "dm_inbound=1, "
            "dm_inbound_at=COALESCE(dm_inbound_at, ?), "
            "reply_status=CASE WHEN reply_status IN ('new','captured','draft','sent','replied','pending') "
            "THEN 'dm_inbound' ELSE reply_status END, "
            "updated_at=? WHERE " + where,
            tuple([cid, cid, now, now] + match_args),
        )
        return len(hits)

    # ------------------------------------------------------------ 多租户插件状态与管理员全局策略
    def get_user_plugins(self, user_id: str) -> Dict[str, Dict[str, Any]]:
        uid = str(user_id or "").strip()
        if not uid:
            return {}
        rows = self.query(
            "SELECT plugin_id, installed, enabled, installed_at, updated_at "
            "FROM user_plugins WHERE user_id=?",
            (uid,),
        )
        return {
            str(r["plugin_id"]): {
                "plugin_id": str(r["plugin_id"]),
                "installed": bool(r.get("installed")),
                "enabled": bool(r.get("enabled")),
                "installed_at": float(r.get("installed_at") or 0),
                "updated_at": float(r.get("updated_at") or 0),
            }
            for r in rows
            if r.get("plugin_id")
        }

    def get_user_plugin(self, user_id: str, plugin_id: str) -> Optional[Dict[str, Any]]:
        uid = str(user_id or "").strip()
        pid = str(plugin_id or "").strip()
        if not uid or not pid:
            return None
        r = self.query_one(
            "SELECT plugin_id, installed, enabled, installed_at, updated_at "
            "FROM user_plugins WHERE user_id=? AND plugin_id=?",
            (uid, pid),
        )
        if not r:
            return None
        return {
            "plugin_id": str(r["plugin_id"]),
            "installed": bool(r.get("installed")),
            "enabled": bool(r.get("enabled")),
            "installed_at": float(r.get("installed_at") or 0),
            "updated_at": float(r.get("updated_at") or 0),
        }

    async def set_user_plugin(
        self, user_id: str, plugin_id: str, *, installed: bool, enabled: bool
    ) -> Dict[str, Any]:
        uid = str(user_id or "").strip()
        pid = str(plugin_id or "").strip()
        now = time.time()
        cur = self.get_user_plugin(uid, pid)
        inst_at = float((cur or {}).get("installed_at") or now) if installed else 0.0
        await self.execute_write(
            "INSERT INTO user_plugins(user_id, plugin_id, installed, enabled, installed_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, plugin_id) DO UPDATE SET "
            "installed=excluded.installed, enabled=excluded.enabled, "
            "installed_at=CASE WHEN excluded.installed=1 AND user_plugins.installed=0 "
            "THEN excluded.updated_at ELSE user_plugins.installed_at END, "
            "updated_at=excluded.updated_at",
            (uid, pid, 1 if installed else 0, 1 if (installed and enabled) else 0, inst_at, now),
        )
        return {
            "user_id": uid,
            "plugin_id": pid,
            "installed": bool(installed),
            "enabled": bool(installed and enabled),
            "updated_at": now,
        }

    def get_plugin_policies(self) -> Dict[str, Dict[str, Any]]:
        rows = self.query(
            "SELECT plugin_id, allow_users, note, updated_by, updated_at FROM plugin_policies"
        )
        return {
            str(r["plugin_id"]): {
                "plugin_id": str(r["plugin_id"]),
                "allow_users": bool(r.get("allow_users", 1)),
                "note": str(r.get("note") or ""),
                "updated_by": str(r.get("updated_by") or ""),
                "updated_at": float(r.get("updated_at") or 0),
            }
            for r in rows
            if r.get("plugin_id")
        }

    def get_plugin_policy(self, plugin_id: str) -> Dict[str, Any]:
        pid = str(plugin_id or "").strip()
        r = self.query_one(
            "SELECT plugin_id, allow_users, note, updated_by, updated_at "
            "FROM plugin_policies WHERE plugin_id=?",
            (pid,),
        )
        if not r:
            return {"plugin_id": pid, "allow_users": True, "note": "", "updated_by": "", "updated_at": 0.0}
        return {
            "plugin_id": str(r["plugin_id"]),
            "allow_users": bool(r.get("allow_users", 1)),
            "note": str(r.get("note") or ""),
            "updated_by": str(r.get("updated_by") or ""),
            "updated_at": float(r.get("updated_at") or 0),
        }

    async def set_plugin_policy(
        self, plugin_id: str, *, allow_users: bool, note: str = "", updated_by: str = "admin"
    ) -> Dict[str, Any]:
        pid = str(plugin_id or "").strip()
        now = time.time()
        await self.execute_write(
            "INSERT INTO plugin_policies(plugin_id, allow_users, note, updated_by, updated_at) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(plugin_id) DO UPDATE SET "
            "allow_users=excluded.allow_users, note=excluded.note, "
            "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (pid, 1 if allow_users else 0, str(note or "")[:300], str(updated_by or "admin"), now),
        )
        return self.get_plugin_policy(pid)

    async def purge_legacy_plugins(self, legacy_ids: Sequence[str]) -> int:
        ids = [str(x).strip() for x in legacy_ids if str(x).strip()]
        if not ids:
            return 0
        ph = ",".join("?" for _ in ids)
        await self.execute_write(f"DELETE FROM plugins WHERE plugin_id IN ({ph})", tuple(ids))
        await self.execute_write(f"DELETE FROM user_plugins WHERE plugin_id IN ({ph})", tuple(ids))
        await self.execute_write(f"DELETE FROM plugin_policies WHERE plugin_id IN ({ph})", tuple(ids))
        return len(ids)

    # ------------------------------------------------------------ 小红书创作工坊 & 发布历史 (按 owner_id 隔离)
    def xhs_ideas_list(
        self, owner_id: str, *, status: Optional[str] = None, limit: int = 200
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 200), 500))
        if status and status in ("new", "used", "published"):
            rows = self.query(
                "SELECT id, owner_id, domain, style, title, hook, points_json, tags_json, status, created_at "
                "FROM xhs_ideas WHERE owner_id=? AND status=? ORDER BY created_at DESC LIMIT ?",
                (oid, status, lim),
            )
        else:
            rows = self.query(
                "SELECT id, owner_id, domain, style, title, hook, points_json, tags_json, status, created_at "
                "FROM xhs_ideas WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
                (oid, lim),
            )
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                pts = json.loads(r.get("points_json") or "[]")
            except Exception:
                pts = []
            try:
                tags = json.loads(r.get("tags_json") or "[]")
            except Exception:
                tags = []
            out.append(
                {
                    "id": str(r.get("id") or ""),
                    "owner_id": str(r.get("owner_id") or ""),
                    "domain": str(r.get("domain") or ""),
                    "style": str(r.get("style") or ""),
                    "title": str(r.get("title") or ""),
                    "hook": str(r.get("hook") or ""),
                    "points": pts if isinstance(pts, list) else [],
                    "tags": tags if isinstance(tags, list) else [],
                    "status": str(r.get("status") or "new"),
                    "created_at": float(r.get("created_at") or 0),
                }
            )
        return out

    async def xhs_ideas_insert_many(
        self, owner_id: str, ideas: Sequence[Dict[str, Any]]
    ) -> int:
        oid = str(owner_id or "").strip()
        if not oid or not ideas:
            return 0
        now = time.time()
        inserted = 0
        for it in ideas:
            iid = str(it.get("id") or ("i" + uuid.uuid4().hex[:10]))
            await self.execute_write(
                "INSERT OR REPLACE INTO xhs_ideas"
                "(id, owner_id, domain, style, title, hook, points_json, tags_json, status, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    iid,
                    oid,
                    str(it.get("domain") or "")[:80],
                    str(it.get("style") or "")[:40],
                    str(it.get("title") or "")[:80],
                    str(it.get("hook") or "")[:200],
                    json.dumps(it.get("points") or [], ensure_ascii=False),
                    json.dumps(it.get("tags") or [], ensure_ascii=False),
                    str(it.get("status") or "new"),
                    float(it.get("created_at") or now),
                ),
            )
            inserted += 1
        return inserted

    async def xhs_ideas_mark(
        self, owner_id: str, idea_id: str, status: str
    ) -> bool:
        oid = str(owner_id or "").strip()
        iid = str(idea_id or "").strip()
        st = status if status in ("new", "used", "published") else "used"
        row = self.query_one(
            "SELECT id FROM xhs_ideas WHERE id=? AND owner_id=?",
            (iid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "UPDATE xhs_ideas SET status=? WHERE id=? AND owner_id=?",
            (st, iid, oid),
        )
        return True

    async def xhs_ideas_delete(self, owner_id: str, idea_id: str) -> bool:
        oid = str(owner_id or "").strip()
        iid = str(idea_id or "").strip()
        row = self.query_one(
            "SELECT id FROM xhs_ideas WHERE id=? AND owner_id=?",
            (iid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "DELETE FROM xhs_ideas WHERE id=? AND owner_id=?",
            (iid, oid),
        )
        return True

    async def xhs_publish_history_add(
        self,
        owner_id: str,
        *,
        account_id: str = "",
        title: str = "",
        content: str = "",
        tags: Optional[List[str]] = None,
        images: Optional[List[str]] = None,
        visibility: str = "公开可见",
        is_original: bool = True,
        schedule_at: str = "",
        via: str = "protocol",
        ok: bool = False,
        note_id: str = "",
        share_link: str = "",
        detail: str = "",
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        rid = "pub_" + uuid.uuid4().hex[:12]
        now = time.time()
        await self.execute_write(
            "INSERT INTO xhs_publish_history"
            "(id, owner_id, account_id, title, content, tags_json, images_json, visibility, "
            "is_original, schedule_at, via, ok, note_id, share_link, detail, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rid,
                oid,
                str(account_id or ""),
                str(title or "")[:100],
                str(content or "")[:2000],
                json.dumps(tags or [], ensure_ascii=False),
                json.dumps(images or [], ensure_ascii=False),
                str(visibility or "公开可见")[:32],
                1 if is_original else 0,
                str(schedule_at or "")[:40],
                str(via or "protocol")[:24],
                1 if ok else 0,
                str(note_id or "")[:64],
                str(share_link or "")[:300],
                str(detail or "")[:500],
                now,
            ),
        )
        return {
            "id": rid,
            "owner_id": oid,
            "account_id": str(account_id or ""),
            "title": str(title or "")[:100],
            "visibility": str(visibility or "公开可见")[:32],
            "is_original": bool(is_original),
            "schedule_at": str(schedule_at or ""),
            "via": str(via or "protocol"),
            "ok": bool(ok),
            "note_id": str(note_id or ""),
            "share_link": str(share_link or ""),
            "detail": str(detail or ""),
            "created_at": now,
        }

    def xhs_publish_history_list(
        self, owner_id: str, *, limit: int = 50
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        rows = self.query(
            "SELECT id, owner_id, account_id, title, content, tags_json, images_json, "
            "visibility, is_original, schedule_at, via, ok, note_id, share_link, detail, created_at "
            "FROM xhs_publish_history WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
            (oid, lim),
        )
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                tags = json.loads(r.get("tags_json") or "[]")
            except Exception:
                tags = []
            try:
                imgs = json.loads(r.get("images_json") or "[]")
            except Exception:
                imgs = []
            out.append(
                {
                    "id": str(r.get("id") or ""),
                    "owner_id": str(r.get("owner_id") or ""),
                    "account_id": str(r.get("account_id") or ""),
                    "title": str(r.get("title") or ""),
                    "content": str(r.get("content") or ""),
                    "tags": tags if isinstance(tags, list) else [],
                    "images": imgs if isinstance(imgs, list) else [],
                    "visibility": str(r.get("visibility") or ""),
                    "is_original": bool(r.get("is_original", 1)),
                    "schedule_at": str(r.get("schedule_at") or ""),
                    "via": str(r.get("via") or "protocol"),
                    "ok": bool(r.get("ok", 0)),
                    "note_id": str(r.get("note_id") or ""),
                    "share_link": str(r.get("share_link") or ""),
                    "detail": str(r.get("detail") or ""),
                    "created_at": float(r.get("created_at") or 0),
                }
            )
        return out

    # ------------------------------------------------------------ 小红书生图服务配置 (按 owner_id 隔离 + Key 密文落库)
    def xhs_image_services_list(
        self, owner_id: str, *, include_secret: bool = False
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        rows = self.query(
            "SELECT id, owner_id, name, protocol, base_url, api_key_enc, api_key_mask, "
            "model, size, ref_image, is_default, created_at, updated_at "
            "FROM xhs_image_services WHERE owner_id=? "
            "ORDER BY is_default DESC, updated_at DESC",
            (oid,),
        )
        box = None
        if include_secret:
            try:
                from .cryptobox import get_box

                box = get_box()
            except Exception:
                box = None
        out: List[Dict[str, Any]] = []
        for r in rows:
            sid = str(r.get("id") or "")
            item: Dict[str, Any] = {
                "id": sid,
                "owner_id": str(r.get("owner_id") or ""),
                "name": str(r.get("name") or "生图服务"),
                "protocol": str(r.get("protocol") or ""),
                "base_url": str(r.get("base_url") or ""),
                "api_key_masked": str(r.get("api_key_mask") or ""),
                "has_api_key": bool(r.get("api_key_enc")),
                "model": str(r.get("model") or ""),
                "size": str(r.get("size") or ""),
                "ref_image": str(r.get("ref_image") or ""),
                "is_default": bool(r.get("is_default", 0)),
                "created_at": float(r.get("created_at") or 0),
                "updated_at": float(r.get("updated_at") or 0),
            }
            if include_secret and box is not None and r.get("api_key_enc"):
                try:
                    item["api_key"] = box.open(str(r["api_key_enc"]), f"xhs_img:{sid}")
                except Exception:
                    item["api_key"] = ""
            elif include_secret:
                item["api_key"] = ""
            out.append(item)
        return out

    def xhs_image_service_get(
        self, owner_id: str, service_id: str, *, include_secret: bool = False
    ) -> Optional[Dict[str, Any]]:
        sid = str(service_id or "").strip()
        for item in self.xhs_image_services_list(owner_id, include_secret=include_secret):
            if item["id"] == sid:
                return item
        return None

    async def xhs_image_service_upsert(
        self,
        owner_id: str,
        *,
        service_id: Optional[str] = None,
        name: str = "生图服务",
        protocol: str = "",
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        size: str = "",
        ref_image: str = "",
    ) -> Dict[str, Any]:
        from .cryptobox import get_box, mask_secret

        oid = str(owner_id or "").strip()
        now = time.time()
        box = get_box()
        sid = (service_id or "").strip()

        if sid:
            existing = self.query_one(
                "SELECT id, api_key_enc, api_key_mask, is_default, created_at "
                "FROM xhs_image_services WHERE id=? AND owner_id=?",
                (sid, oid),
            )
            if not existing:
                raise KeyError("生图服务不存在或无权操作")
            if (api_key or "").strip():
                key_clean = api_key.strip()
                key_enc = box.seal(key_clean, f"xhs_img:{sid}")
                key_mask = mask_secret(key_clean)
            else:
                key_enc = str(existing.get("api_key_enc") or "")
                key_mask = str(existing.get("api_key_mask") or "")
            await self.execute_write(
                "UPDATE xhs_image_services SET name=?, protocol=?, base_url=?, "
                "api_key_enc=?, api_key_mask=?, model=?, size=?, ref_image=?, updated_at=? "
                "WHERE id=? AND owner_id=?",
                (
                    (name or "生图服务").strip()[:60],
                    (protocol or "").strip()[:24],
                    (base_url or "").strip()[:300],
                    key_enc,
                    key_mask,
                    (model or "").strip()[:120],
                    (size or "").strip()[:32],
                    (ref_image or "").strip()[:200],
                    now,
                    sid,
                    oid,
                ),
            )
        else:
            sid = "is" + uuid.uuid4().hex[:10]
            key_clean = (api_key or "").strip()
            key_enc = box.seal(key_clean, f"xhs_img:{sid}") if key_clean else ""
            key_mask = mask_secret(key_clean) if key_clean else ""
            # 新建服务自动设为默认（方便立即使用）
            await self.execute_write(
                "UPDATE xhs_image_services SET is_default=0 WHERE owner_id=?",
                (oid,),
            )
            await self.execute_write(
                "INSERT INTO xhs_image_services"
                "(id, owner_id, name, protocol, base_url, api_key_enc, api_key_mask, "
                "model, size, ref_image, is_default, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    sid,
                    oid,
                    (name or "生图服务").strip()[:60],
                    (protocol or "").strip()[:24],
                    (base_url or "").strip()[:300],
                    key_enc,
                    key_mask,
                    (model or "").strip()[:120],
                    (size or "").strip()[:32],
                    (ref_image or "").strip()[:200],
                    now,
                    now,
                ),
            )
        res = self.xhs_image_service_get(oid, sid, include_secret=False)
        assert res is not None
        return res

    async def xhs_image_service_delete(self, owner_id: str, service_id: str) -> bool:
        oid = str(owner_id or "").strip()
        sid = str(service_id or "").strip()
        row = self.query_one(
            "SELECT id, is_default FROM xhs_image_services WHERE id=? AND owner_id=?",
            (sid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "DELETE FROM xhs_image_services WHERE id=? AND owner_id=?",
            (sid, oid),
        )
        if row.get("is_default"):
            nxt = self.query_one(
                "SELECT id FROM xhs_image_services WHERE owner_id=? ORDER BY updated_at DESC LIMIT 1",
                (oid,),
            )
            if nxt and nxt.get("id"):
                await self.execute_write(
                    "UPDATE xhs_image_services SET is_default=1 WHERE id=? AND owner_id=?",
                    (str(nxt["id"]), oid),
                )
        return True

    async def xhs_image_service_set_default(self, owner_id: str, service_id: str) -> bool:
        oid = str(owner_id or "").strip()
        sid = str(service_id or "").strip()
        row = self.query_one(
            "SELECT id FROM xhs_image_services WHERE id=? AND owner_id=?",
            (sid, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "UPDATE xhs_image_services SET is_default=0 WHERE owner_id=?",
            (oid,),
        )
        await self.execute_write(
            "UPDATE xhs_image_services SET is_default=1, updated_at=? WHERE id=? AND owner_id=?",
            (time.time(), sid, oid),
        )
        return True

    # ------------------------------------------------------------ 小红书笔记草稿箱 (按 owner_id 严格隔离)
    def xhs_drafts_list(self, owner_id: str, *, limit: int = 50) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        rows = self.query(
            "SELECT id, owner_id, title, content, tags_json, images_json, image_prompts_json, "
            "visibility, is_original, schedule_at, meta_json, created_at, updated_at "
            "FROM xhs_drafts WHERE owner_id=? ORDER BY updated_at DESC LIMIT ?",
            (oid, lim),
        )
        out: List[Dict[str, Any]] = []
        for r in rows:
            def _j(raw: Any, default: Any) -> Any:
                try:
                    val = json.loads(raw or "")
                    return val if isinstance(val, type(default)) else default
                except Exception:
                    return default

            out.append(
                {
                    "id": str(r.get("id") or ""),
                    "owner_id": str(r.get("owner_id") or ""),
                    "title": str(r.get("title") or ""),
                    "content": str(r.get("content") or ""),
                    "tags": _j(r.get("tags_json"), []),
                    "images": _j(r.get("images_json"), []),
                    "image_prompts": _j(r.get("image_prompts_json"), []),
                    "visibility": str(r.get("visibility") or "仅自己可见"),
                    "is_original": bool(r.get("is_original", 1)),
                    "schedule_at": str(r.get("schedule_at") or ""),
                    "meta": _j(r.get("meta_json"), {}),
                    "created_at": float(r.get("created_at") or 0),
                    "updated_at": float(r.get("updated_at") or 0),
                }
            )
        return out

    async def xhs_draft_upsert(
        self,
        owner_id: str,
        *,
        draft_id: Optional[str] = None,
        title: str = "",
        content: str = "",
        tags: Optional[List[str]] = None,
        images: Optional[List[Any]] = None,
        image_prompts: Optional[List[str]] = None,
        visibility: str = "仅自己可见",
        is_original: bool = True,
        schedule_at: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        now = time.time()
        did = (draft_id or "").strip()
        if did:
            row = self.query_one(
                "SELECT id FROM xhs_drafts WHERE id=? AND owner_id=?",
                (did, oid),
            )
            if not row:
                raise KeyError("草稿不存在或无权操作")
            await self.execute_write(
                "UPDATE xhs_drafts SET title=?, content=?, tags_json=?, images_json=?, "
                "image_prompts_json=?, visibility=?, is_original=?, schedule_at=?, meta_json=?, updated_at=? "
                "WHERE id=? AND owner_id=?",
                (
                    str(title or "")[:100],
                    str(content or "")[:2500],
                    json.dumps(tags or [], ensure_ascii=False),
                    json.dumps(images or [], ensure_ascii=False),
                    json.dumps(image_prompts or [], ensure_ascii=False),
                    str(visibility or "仅自己可见")[:32],
                    1 if is_original else 0,
                    str(schedule_at or "")[:40],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    did,
                    oid,
                ),
            )
        else:
            did = "dr_" + uuid.uuid4().hex[:10]
            await self.execute_write(
                "INSERT INTO xhs_drafts"
                "(id, owner_id, title, content, tags_json, images_json, image_prompts_json, "
                "visibility, is_original, schedule_at, meta_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    did,
                    oid,
                    str(title or "")[:100],
                    str(content or "")[:2500],
                    json.dumps(tags or [], ensure_ascii=False),
                    json.dumps(images or [], ensure_ascii=False),
                    json.dumps(image_prompts or [], ensure_ascii=False),
                    str(visibility or "仅自己可见")[:32],
                    1 if is_original else 0,
                    str(schedule_at or "")[:40],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        for item in self.xhs_drafts_list(oid, limit=200):
            if item["id"] == did:
                return item
        return {"id": did, "owner_id": oid, "title": title, "updated_at": now}

    async def xhs_draft_delete(self, owner_id: str, draft_id: str) -> bool:
        oid = str(owner_id or "").strip()
        did = str(draft_id or "").strip()
        row = self.query_one(
            "SELECT id FROM xhs_drafts WHERE id=? AND owner_id=?",
            (did, oid),
        )
        if not row:
            return False
        await self.execute_write(
            "DELETE FROM xhs_drafts WHERE id=? AND owner_id=?",
            (did, oid),
        )
        return True

    # ------------------------------------------------------------ 全平台统一媒体素材库 (严格按 owner_id 隔离)
    @staticmethod
    def _row_to_media_asset(r: Dict[str, Any]) -> Dict[str, Any]:
        def _j(raw: Any, default: Any) -> Any:
            try:
                val = json.loads(raw or "")
                return val if isinstance(val, type(default)) else default
            except Exception:
                return default

        aid = str(r.get("id") or "")
        return {
            "id": aid,
            "owner_id": str(r.get("owner_id") or ""),
            "kind": str(r.get("kind") or "image"),
            "title": str(r.get("title") or ""),
            "tags": _j(r.get("tags_json"), []),
            "source": str(r.get("source") or "manual"),
            "source_platform": str(r.get("source_platform") or "global"),
            "file_name": str(r.get("file_name") or ""),
            "mime": str(r.get("mime") or "application/octet-stream"),
            "size_bytes": int(r.get("size_bytes") or 0),
            "width": int(r.get("width") or 0),
            "height": int(r.get("height") or 0),
            "duration_s": float(r.get("duration_s") or 0),
            "prompt": str(r.get("prompt") or ""),
            "meta": _j(r.get("meta_json"), {}),
            "sha256": str(r.get("sha256") or ""),
            "url": f"/api/media_assets/{aid}/file",
            "created_at": float(r.get("created_at") or 0),
        }

    def media_assets_list(
        self,
        owner_id: str,
        *,
        kind: str = "",
        source: str = "",
        platform: str = "",
        q: str = "",
        limit: int = 80,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        conds = ["owner_id=?"]
        args: List[Any] = [oid]
        if kind in ("image", "video"):
            conds.append("kind=?")
            args.append(kind)
        if source.strip():
            conds.append("source=?")
            args.append(source.strip())
        if platform.strip():
            conds.append("source_platform=?")
            args.append(platform.strip())
        if q.strip():
            like = f"%{q.strip()}%"
            conds.append("(title LIKE ? OR tags_json LIKE ? OR prompt LIKE ? OR file_name LIKE ?)")
            args.extend([like, like, like, like])
        lim = max(1, min(int(limit or 80), 200))
        off = max(0, int(offset or 0))
        sql = (
            "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
            f"FROM media_assets WHERE {' AND '.join(conds)} ORDER BY created_at DESC LIMIT ? OFFSET ?"
        )
        args.extend([lim, off])
        return [self._row_to_media_asset(r) for r in self.query(sql, tuple(args))]

    def media_assets_stats(self, owner_id: str) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        if not oid:
            return {"total": 0, "images": 0, "videos": 0, "total_bytes": 0, "by_source": {}}
        rows = self.query(
            "SELECT kind, source, COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS bytes "
            "FROM media_assets WHERE owner_id=? GROUP BY kind, source",
            (oid,),
        )
        images = 0
        videos = 0
        total_bytes = 0
        by_source: Dict[str, int] = {}
        for r in rows:
            cnt = int(r.get("cnt") or 0)
            b = int(r.get("bytes") or 0)
            k = str(r.get("kind") or "image")
            src = str(r.get("source") or "manual")
            if k == "video":
                videos += cnt
            else:
                images += cnt
            total_bytes += b
            by_source[src] = by_source.get(src, 0) + cnt
        return {
            "total": images + videos,
            "images": images,
            "videos": videos,
            "total_bytes": total_bytes,
            "by_source": by_source,
        }

    def media_asset_get(self, owner_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        aid = str(asset_id or "").strip()
        if not oid or not aid:
            return None
        row = self.query_one(
            "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
            "FROM media_assets WHERE id=? AND owner_id=?",
            (aid, oid),
        )
        return self._row_to_media_asset(row) if row else None

    def media_asset_find_by_sha256(self, owner_id: str, sha256: str) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        digest = str(sha256 or "").strip().lower()
        if not oid or not digest:
            return None
        row = self.query_one(
            "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
            "FROM media_assets WHERE owner_id=? AND sha256=? ORDER BY created_at DESC LIMIT 1",
            (oid, digest),
        )
        return self._row_to_media_asset(row) if row else None

    def media_assets_find_by_sha256_batch(
        self, owner_id: str, hashes: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        clean = list(dict.fromkeys(str(h or "").strip().lower() for h in (hashes or []) if str(h or "").strip()))
        if not oid or not clean:
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        # 分批查询，避免超长 IN 子句
        for i in range(0, len(clean), 50):
            chunk = clean[i : i + 50]
            placeholders = ",".join(["?"] * len(chunk))
            rows = self.query(
                "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
                "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
                f"FROM media_assets WHERE owner_id=? AND sha256 IN ({placeholders}) ORDER BY created_at DESC",
                tuple([oid] + chunk),
            )
            for r in rows:
                item = self._row_to_media_asset(r)
                h = item.get("sha256") or ""
                if h and h not in out:
                    out[h] = item
        return out

    def media_assets_list_unhashed_by_size(
        self, owner_id: str, size_bytes: int, limit: int = 20
    ) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid or int(size_bytes or 0) <= 0:
            return []
        rows = self.query(
            "SELECT id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at "
            "FROM media_assets WHERE owner_id=? AND (sha256 IS NULL OR sha256='') AND size_bytes=? "
            "ORDER BY created_at DESC LIMIT ?",
            (oid, int(size_bytes), max(1, min(int(limit or 20), 50))),
        )
        return [self._row_to_media_asset(r) for r in rows]

    async def media_asset_set_sha256(self, owner_id: str, asset_id: str, sha256: str) -> None:
        oid = str(owner_id or "").strip()
        aid = str(asset_id or "").strip()
        digest = str(sha256 or "").strip().lower()
        if not oid or not aid or not digest:
            return
        await self.execute_write(
            "UPDATE media_assets SET sha256=? WHERE id=? AND owner_id=?",
            (digest, aid, oid),
        )

    async def media_asset_insert(
        self,
        owner_id: str,
        *,
        asset_id: str,
        kind: str,
        title: str,
        tags: Optional[List[str]],
        source: str,
        source_platform: str,
        file_name: str,
        mime: str,
        size_bytes: int,
        width: int = 0,
        height: int = 0,
        duration_s: float = 0.0,
        prompt: str = "",
        meta: Optional[Dict[str, Any]] = None,
        sha256: str = "",
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        now = time.time()
        await self.execute_write(
            "INSERT INTO media_assets"
            "(id, owner_id, kind, title, tags_json, source, source_platform, file_name, "
            "mime, size_bytes, width, height, duration_s, prompt, meta_json, sha256, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                asset_id,
                oid,
                "video" if kind == "video" else "image",
                str(title or "")[:120],
                json.dumps(tags or [], ensure_ascii=False),
                str(source or "manual")[:40],
                str(source_platform or "global")[:32],
                str(file_name),
                str(mime or "application/octet-stream")[:80],
                int(size_bytes or 0),
                int(width or 0),
                int(height or 0),
                float(duration_s or 0.0),
                str(prompt or "")[:1000],
                json.dumps(meta or {}, ensure_ascii=False),
                str(sha256 or "").strip().lower()[:64],
                now,
            ),
        )
        got = self.media_asset_get(oid, asset_id)
        return got or {"id": asset_id, "owner_id": oid, "sha256": str(sha256 or "").strip().lower(), "url": f"/api/media_assets/{asset_id}/file"}

    async def media_asset_update(
        self,
        owner_id: str,
        asset_id: str,
        *,
        title: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        aid = str(asset_id or "").strip()
        cur = self.media_asset_get(oid, aid)
        if not cur:
            return None
        new_title = cur["title"] if title is None else str(title).strip()[:120]
        new_tags = cur["tags"] if tags is None else [str(t).strip().lstrip("#") for t in tags if str(t).strip()][:15]
        await self.execute_write(
            "UPDATE media_assets SET title=?, tags_json=? WHERE id=? AND owner_id=?",
            (new_title, json.dumps(new_tags, ensure_ascii=False), aid, oid),
        )
        return self.media_asset_get(oid, aid)

    async def media_asset_delete(self, owner_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        aid = str(asset_id or "").strip()
        cur = self.media_asset_get(oid, aid)
        if not cur:
            return None
        await self.execute_write(
            "DELETE FROM media_assets WHERE id=? AND owner_id=?",
            (aid, oid),
        )
        return cur

    # ------------------------------------------------------------ 抖音发布历史 & 草稿箱 (按 owner_id 严格隔离)
    def douyin_publish_history_list(self, owner_id: str, *, limit: int = 50) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        rows = self.query(
            "SELECT id, owner_id, account_id, publish_type, title, content, tags_json, "
            "media_ids_json, visibility, is_daily, schedule_at, via, ok, aweme_id, share_link, detail, created_at "
            "FROM douyin_publish_history WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
            (oid, lim),
        )
        out: List[Dict[str, Any]] = []
        for r in rows:
            def _jl(raw: Any) -> List[Any]:
                try:
                    v = json.loads(raw or "[]")
                    return v if isinstance(v, list) else []
                except Exception:
                    return []

            out.append({
                "id": str(r.get("id") or ""),
                "owner_id": str(r.get("owner_id") or ""),
                "account_id": str(r.get("account_id") or ""),
                "publish_type": str(r.get("publish_type") or "video"),
                "title": str(r.get("title") or ""),
                "content": str(r.get("content") or ""),
                "tags": _jl(r.get("tags_json")),
                "media_ids": _jl(r.get("media_ids_json")),
                "visibility": str(r.get("visibility") or "公开可见"),
                "is_daily": bool(r.get("is_daily", 0)),
                "schedule_at": str(r.get("schedule_at") or ""),
                "via": str(r.get("via") or "creator_web"),
                "ok": bool(r.get("ok", 0)),
                "aweme_id": str(r.get("aweme_id") or ""),
                "share_link": str(r.get("share_link") or ""),
                "detail": str(r.get("detail") or ""),
                "created_at": float(r.get("created_at") or 0),
            })
        return out

    async def douyin_publish_history_add(
        self,
        owner_id: str,
        *,
        account_id: str,
        publish_type: str,
        title: str,
        content: str,
        tags: List[str],
        media_ids: List[str],
        visibility: str,
        is_daily: bool,
        schedule_at: str,
        via: str,
        ok: bool,
        aweme_id: str = "",
        share_link: str = "",
        detail: str = "",
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        rid = "dyp_" + uuid.uuid4().hex[:10]
        now = time.time()
        await self.execute_write(
            "INSERT INTO douyin_publish_history"
            "(id, owner_id, account_id, publish_type, title, content, tags_json, media_ids_json, "
            "visibility, is_daily, schedule_at, via, ok, aweme_id, share_link, detail, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rid,
                oid,
                str(account_id or ""),
                str(publish_type or "video"),
                str(title or "")[:120],
                str(content or "")[:2500],
                json.dumps(tags or [], ensure_ascii=False),
                json.dumps(media_ids or [], ensure_ascii=False),
                str(visibility or "公开可见")[:32],
                1 if is_daily else 0,
                str(schedule_at or "")[:40],
                str(via or "creator_web")[:32],
                1 if ok else 0,
                str(aweme_id or "")[:64],
                str(share_link or "")[:300],
                str(detail or "")[:1000],
                now,
            ),
        )
        return {
            "id": rid,
            "owner_id": oid,
            "account_id": account_id,
            "publish_type": publish_type,
            "title": title,
            "content": content,
            "tags": tags,
            "media_ids": media_ids,
            "visibility": visibility,
            "is_daily": is_daily,
            "schedule_at": schedule_at,
            "via": via,
            "ok": ok,
            "aweme_id": aweme_id,
            "share_link": share_link,
            "detail": detail,
            "created_at": now,
        }

    def douyin_drafts_list(self, owner_id: str, *, limit: int = 50) -> List[Dict[str, Any]]:
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(int(limit or 50), 200))
        rows = self.query(
            "SELECT id, owner_id, publish_type, title, content, tags_json, media_ids_json, "
            "visibility, is_daily, schedule_at, meta_json, created_at, updated_at "
            "FROM douyin_drafts WHERE owner_id=? ORDER BY updated_at DESC LIMIT ?",
            (oid, lim),
        )
        out: List[Dict[str, Any]] = []
        for r in rows:
            def _j(raw: Any, default: Any) -> Any:
                try:
                    v = json.loads(raw or "")
                    return v if isinstance(v, type(default)) else default
                except Exception:
                    return default

            out.append({
                "id": str(r.get("id") or ""),
                "owner_id": str(r.get("owner_id") or ""),
                "publish_type": str(r.get("publish_type") or "video"),
                "title": str(r.get("title") or ""),
                "content": str(r.get("content") or ""),
                "tags": _j(r.get("tags_json"), []),
                "media_ids": _j(r.get("media_ids_json"), []),
                "visibility": str(r.get("visibility") or "公开可见"),
                "is_daily": bool(r.get("is_daily", 0)),
                "schedule_at": str(r.get("schedule_at") or ""),
                "meta": _j(r.get("meta_json"), {}),
                "created_at": float(r.get("created_at") or 0),
                "updated_at": float(r.get("updated_at") or 0),
            })
        return out

    async def douyin_draft_upsert(
        self,
        owner_id: str,
        *,
        draft_id: Optional[str] = None,
        publish_type: str = "video",
        title: str = "",
        content: str = "",
        tags: Optional[List[str]] = None,
        media_ids: Optional[List[str]] = None,
        visibility: str = "公开可见",
        is_daily: bool = False,
        schedule_at: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        oid = str(owner_id or "").strip()
        now = time.time()
        did = (draft_id or "").strip()
        if did:
            row = self.query_one("SELECT id FROM douyin_drafts WHERE id=? AND owner_id=?", (did, oid))
            if not row:
                raise KeyError("草稿不存在或无权操作")
            await self.execute_write(
                "UPDATE douyin_drafts SET publish_type=?, title=?, content=?, tags_json=?, "
                "media_ids_json=?, visibility=?, is_daily=?, schedule_at=?, meta_json=?, updated_at=? "
                "WHERE id=? AND owner_id=?",
                (
                    str(publish_type or "video")[:24],
                    str(title or "")[:120],
                    str(content or "")[:2500],
                    json.dumps(tags or [], ensure_ascii=False),
                    json.dumps(media_ids or [], ensure_ascii=False),
                    str(visibility or "公开可见")[:32],
                    1 if is_daily else 0,
                    str(schedule_at or "")[:40],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    did,
                    oid,
                ),
            )
        else:
            did = "dyd_" + uuid.uuid4().hex[:10]
            await self.execute_write(
                "INSERT INTO douyin_drafts"
                "(id, owner_id, publish_type, title, content, tags_json, media_ids_json, "
                "visibility, is_daily, schedule_at, meta_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    did,
                    oid,
                    str(publish_type or "video")[:24],
                    str(title or "")[:120],
                    str(content or "")[:2500],
                    json.dumps(tags or [], ensure_ascii=False),
                    json.dumps(media_ids or [], ensure_ascii=False),
                    str(visibility or "公开可见")[:32],
                    1 if is_daily else 0,
                    str(schedule_at or "")[:40],
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        for item in self.douyin_drafts_list(oid, limit=200):
            if item["id"] == did:
                return item
        return {"id": did, "owner_id": oid, "title": title, "updated_at": now}

    async def douyin_draft_delete(self, owner_id: str, draft_id: str) -> bool:
        oid = str(owner_id or "").strip()
        did = str(draft_id or "").strip()
        row = self.query_one("SELECT id FROM douyin_drafts WHERE id=? AND owner_id=?", (did, oid))
        if not row:
            return False
        await self.execute_write("DELETE FROM douyin_drafts WHERE id=? AND owner_id=?", (did, oid))
        return True


_store: Optional[Store] = None


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store()
    return _store
