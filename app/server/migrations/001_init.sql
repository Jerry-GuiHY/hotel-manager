-- 001 系统与审计核心
-- 版本：1
-- 说明：系统元信息、设置、变更事件、字段项、对象版本、附件、状态定义。
--      业务表在后续迁移中加入，保持版本化演进（对应 S1.3）。

CREATE TABLE IF NOT EXISTS schema_migration (
    version     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    checksum    TEXT NOT NULL,
    applied_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sys_meta (
    key         TEXT PRIMARY KEY,
    value       TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS app_settings (
    key         TEXT PRIMARY KEY,
    value       TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS change_event (
    event_id        TEXT PRIMARY KEY,
    seq             INTEGER NOT NULL UNIQUE,
    conference_id   TEXT,
    event_type      TEXT NOT NULL,
    category        TEXT,
    occurred_at     TEXT NOT NULL,
    recorded_at     TEXT NOT NULL,
    device_id       TEXT NOT NULL,
    operator        TEXT,
    source_type     TEXT,
    source_ref      TEXT,
    reason_type     TEXT,
    reason_text     TEXT,
    requested_by    TEXT,
    description     TEXT,
    batch_id        TEXT,
    rule_snapshot   TEXT,
    parent_event_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_event_time ON change_event (recorded_at);
CREATE INDEX IF NOT EXISTS idx_event_conf ON change_event (conference_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_event_type ON change_event (event_type);

CREATE TABLE IF NOT EXISTS change_item (
    item_id         TEXT PRIMARY KEY,
    event_id        TEXT NOT NULL,
    seq             INTEGER NOT NULL,
    object_type     TEXT NOT NULL,
    object_id       TEXT NOT NULL,
    field_key       TEXT NOT NULL,
    before_json     TEXT,
    after_json      TEXT,
    FOREIGN KEY (event_id) REFERENCES change_event (event_id)
);

CREATE INDEX IF NOT EXISTS idx_item_event ON change_item (event_id);
CREATE INDEX IF NOT EXISTS idx_item_obj ON change_item (object_type, object_id);

CREATE TABLE IF NOT EXISTS obj_version (
    version_id      TEXT PRIMARY KEY,
    obj_type        TEXT NOT NULL,
    obj_id          TEXT NOT NULL,
    valid_from_seq  INTEGER NOT NULL,
    state_json      TEXT NOT NULL,
    is_delete       INTEGER NOT NULL DEFAULT 0,
    base_version_id TEXT,
    origin_device   TEXT NOT NULL,
    origin_event_id TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_version_obj ON obj_version (obj_type, obj_id, valid_from_seq DESC);
CREATE INDEX IF NOT EXISTS idx_version_seq ON obj_version (valid_from_seq);

CREATE TABLE IF NOT EXISTS attachment (
    attachment_id   TEXT PRIMARY KEY,
    sha256          TEXT NOT NULL,
    original_name   TEXT NOT NULL,
    mime            TEXT,
    size            INTEGER NOT NULL,
    rel_path        TEXT NOT NULL,
    source          TEXT,
    created_at      TEXT NOT NULL,
    created_by      TEXT
);

CREATE INDEX IF NOT EXISTS idx_attachment_sha ON attachment (sha256);

CREATE TABLE IF NOT EXISTS event_attachment (
    event_id        TEXT NOT NULL,
    attachment_id   TEXT NOT NULL,
    note            TEXT,
    PRIMARY KEY (event_id, attachment_id)
);

CREATE TABLE IF NOT EXISTS status_def (
    status_id       TEXT PRIMARY KEY,
    dimension       TEXT NOT NULL,
    code            TEXT NOT NULL,
    label           TEXT NOT NULL,
    impact          TEXT NOT NULL,
    order_index     INTEGER NOT NULL DEFAULT 0,
    is_default      INTEGER NOT NULL DEFAULT 0,
    is_active       INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_status_dim ON status_def (dimension, order_index);

CREATE TABLE IF NOT EXISTS field_def (
    field_id        TEXT PRIMARY KEY,
    scope           TEXT NOT NULL,
    conference_id   TEXT,
    key             TEXT NOT NULL,
    label           TEXT NOT NULL,
    data_type       TEXT NOT NULL,
    required        INTEGER NOT NULL DEFAULT 0,
    default_value   TEXT,
    options_json    TEXT,
    order_index     INTEGER NOT NULL DEFAULT 0,
    is_active       INTEGER NOT NULL DEFAULT 1,
    internal_semantic TEXT
);

CREATE INDEX IF NOT EXISTS idx_field_scope ON field_def (scope, conference_id);

CREATE TABLE IF NOT EXISTS field_option (
    option_id       TEXT PRIMARY KEY,
    field_id        TEXT NOT NULL,
    code            TEXT NOT NULL,
    label           TEXT NOT NULL,
    order_index     INTEGER NOT NULL DEFAULT 0,
    is_active       INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (field_id) REFERENCES field_def (field_id)
);

CREATE TABLE IF NOT EXISTS field_value (
    owner_type      TEXT NOT NULL,
    owner_id        TEXT NOT NULL,
    field_id        TEXT NOT NULL,
    value_json      TEXT,
    updated_seq     INTEGER NOT NULL,
    PRIMARY KEY (owner_type, owner_id, field_id)
);
