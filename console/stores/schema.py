# -*- coding: utf-8 -*-
"""SQLite Schema DDL、索引与启动增量迁移。"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Dict, List, Tuple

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

-- ---------------------------------------------------------------- 抖音博主分析历史快照
-- ⚠ 只落**精简后的公开字段**: profile 摘要 + posts 摘要 + 派生指标。
--   绝不落 Cookie / Authorization / 原始上游响应 / 任何密钥 (SEC 要求)。
--   owner_id + account_id 双列 → 租户改写器按属主与账号双重隔离。
CREATE TABLE IF NOT EXISTS creator_snapshots (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT NOT NULL,          -- 租户属主 (多租户隔离)
    account_id  TEXT NOT NULL DEFAULT '',
    sec_uid     TEXT NOT NULL DEFAULT '',
    nickname    TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL DEFAULT 0,
    max_items   INTEGER NOT NULL DEFAULT 0,
    payload     TEXT NOT NULL DEFAULT '{}',   -- JSON: profile+posts 精简
    metrics     TEXT NOT NULL DEFAULT '{}'    -- JSON: compute_creator_metrics
);
-- ⚠ creator_snapshots 的索引**不在 SCHEMA 里建**: 旧库若已存在同名残表
--   (缺列), SCHEMA 的 executescript 会因建索引失败直接炸掉启动。
--   索引统一放到 __init__ 的 _idx_sql 循环 (失败即跳过), 迁移后再补。

-- ---------------------------------------------------------------- 录像分段索引 & 自动剪辑工坊
CREATE TABLE IF NOT EXISTS recording_segments (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT NOT NULL DEFAULT '',
    account_id  TEXT NOT NULL DEFAULT '',
    room_id     TEXT NOT NULL DEFAULT '',
    anchor      TEXT NOT NULL DEFAULT '',
    file_path   TEXT UNIQUE NOT NULL,
    started_at  REAL NOT NULL DEFAULT 0,
    ended_at    REAL NOT NULL DEFAULT 0,
    duration_s  REAL NOT NULL DEFAULT 0,
    size_bytes  INTEGER NOT NULL DEFAULT 0,
    width       INTEGER NOT NULL DEFAULT 0,
    height      INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_rec_seg_owner_room_start
    ON recording_segments(owner_id, room_id, started_at DESC);

CREATE TABLE IF NOT EXISTS auto_edit_projects (
    id              TEXT PRIMARY KEY,
    owner_id        TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    mode            TEXT NOT NULL DEFAULT 'highlight',
    status          TEXT NOT NULL DEFAULT 'draft',
    edl_json        TEXT NOT NULL DEFAULT '{}',
    source_summary  TEXT NOT NULL DEFAULT '{}',
    proxy_path      TEXT NOT NULL DEFAULT '',
    output_path     TEXT NOT NULL DEFAULT '',
    output_asset_id TEXT NOT NULL DEFAULT '',
    duration_s      REAL NOT NULL DEFAULT 0,
    error           TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL DEFAULT 0,
    updated_at      REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_ae_proj_owner_upd
    ON auto_edit_projects(owner_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS auto_edit_jobs (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL DEFAULT '',
    owner_id        TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'render',
    status          TEXT NOT NULL DEFAULT 'queued',
    stage           TEXT NOT NULL DEFAULT '',
    progress        REAL NOT NULL DEFAULT 0,
    message         TEXT NOT NULL DEFAULT '',
    detail_json     TEXT NOT NULL DEFAULT '{}',
    output_path     TEXT NOT NULL DEFAULT '',
    output_asset_id TEXT NOT NULL DEFAULT '',
    error           TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL DEFAULT 0,
    updated_at      REAL NOT NULL DEFAULT 0,
    finished_at     REAL
);
CREATE INDEX IF NOT EXISTS ix_ae_job_owner_ts
    ON auto_edit_jobs(owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_ae_job_proj_ts
    ON auto_edit_jobs(project_id, created_at DESC);

CREATE TABLE IF NOT EXISTS auto_edit_autopilot_rules (
    owner_id        TEXT PRIMARY KEY,
    enabled         INTEGER NOT NULL DEFAULT 0,
    config_json     TEXT NOT NULL DEFAULT '{}',
    updated_at      REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS auto_edit_autopilot_runs (
    id              TEXT PRIMARY KEY,
    owner_id        TEXT NOT NULL DEFAULT '',
    segment_id      TEXT NOT NULL DEFAULT '',
    room_id         TEXT NOT NULL DEFAULT '',
    anchor          TEXT NOT NULL DEFAULT '',
    source_path     TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'queued',
    score           REAL NOT NULL DEFAULT 0,
    decision_reason TEXT NOT NULL DEFAULT '',
    project_id      TEXT NOT NULL DEFAULT '',
    output_asset_id TEXT NOT NULL DEFAULT '',
    duration_s      REAL NOT NULL DEFAULT 0,
    subtitles_count INTEGER NOT NULL DEFAULT 0,
    detail_json     TEXT NOT NULL DEFAULT '{}',
    created_at      REAL NOT NULL DEFAULT 0,
    updated_at      REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_ae_ap_runs_owner_ts
    ON auto_edit_autopilot_runs(owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_ae_ap_runs_owner_seg
    ON auto_edit_autopilot_runs(owner_id, segment_id);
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

class SchemaMigrationMixin:
    """SQLite Schema DDL、索引与启动增量迁移。"""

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

__all__ = [
    "_LEGACY_ACCOUNT_SECRET_COLUMNS",
    "SCHEMA",
    "ACCOUNT_INDEXES",
    "_ACCOUNT_TABLE_DDL",
    "_ACCOUNT_TABLE_PK",
    "_ACCOUNT_INDEX_NAMES",
    "_PLATFORM_MIGRATE_TABLES",
    "_PLATFORM_INDEX_TABLES",
    "SchemaMigrationMixin",
]
