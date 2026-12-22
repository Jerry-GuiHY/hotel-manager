-- P2：Excel 增量导入、字段映射模板、导入批次与逐行追溯、专家拆分记录

CREATE TABLE IF NOT EXISTS import_batch (
    batch_id        TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    filename        TEXT NOT NULL,
    rel_path        TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    sheet           TEXT,
    header_row      INTEGER,
    mapping_json    TEXT,
    status          TEXT NOT NULL DEFAULT 'uploaded',
    total_rows      INTEGER NOT NULL DEFAULT 0,
    added_rows      INTEGER NOT NULL DEFAULT 0,
    matched_rows    INTEGER NOT NULL DEFAULT 0,
    duplicate_rows  INTEGER NOT NULL DEFAULT 0,
    review_rows     INTEGER NOT NULL DEFAULT 0,
    excluded_rows   INTEGER NOT NULL DEFAULT 0,
    failed_rows     INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    event_id        TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id)
);
CREATE INDEX IF NOT EXISTS idx_import_conf ON import_batch (conference_id, created_at);

CREATE TABLE IF NOT EXISTS import_row (
    row_id          TEXT PRIMARY KEY,
    batch_id        TEXT NOT NULL,
    sheet           TEXT,
    row_no          INTEGER NOT NULL,
    split_index     INTEGER NOT NULL DEFAULT 0,
    raw_json        TEXT,
    status          TEXT NOT NULL,
    message         TEXT,
    participant_id  TEXT,
    expert_id       TEXT,
    FOREIGN KEY (batch_id) REFERENCES import_batch (batch_id)
);
CREATE INDEX IF NOT EXISTS idx_import_row_batch ON import_row (batch_id, row_no);

CREATE TABLE IF NOT EXISTS import_mapping (
    mapping_id      TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    conference_id   TEXT,
    mapping_json    TEXT NOT NULL,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expert_split_log (
    split_id        TEXT PRIMARY KEY,
    merge_id        TEXT NOT NULL,
    master_id       TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    event_id        TEXT,
    created_at      TEXT NOT NULL
);

-- 002 中该表以 merge_id 作主键，无法记录多条迁移；P2 重建（此前无合并数据）
DROP TABLE IF EXISTS expert_merge_move;
CREATE TABLE expert_merge_move (
    move_id         TEXT PRIMARY KEY,
    merge_id        TEXT NOT NULL,
    participant_id  TEXT NOT NULL,
    from_expert_id  TEXT NOT NULL,
    to_expert_id    TEXT NOT NULL,
    action          TEXT NOT NULL DEFAULT 'move'
);
CREATE INDEX IF NOT EXISTS idx_merge_move_merge ON expert_merge_move (merge_id);
CREATE INDEX IF NOT EXISTS idx_merge_move_participant ON expert_merge_move (participant_id);
