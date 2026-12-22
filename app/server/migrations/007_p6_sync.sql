-- P6：数据包交换、实例身份、同步进度、冲突处理中心与旧备份登记（schema 7）
-- 原则：不删除既有结构；仅新增列与表，保证 P5 数据可原地升级。

-- 1) 事件表补记“跨设备来源”与“本机接收/合并时间”
ALTER TABLE change_event ADD COLUMN origin_device TEXT;
ALTER TABLE change_event ADD COLUMN origin_event_id TEXT;
ALTER TABLE change_event ADD COLUMN origin_seq INTEGER;
ALTER TABLE change_event ADD COLUMN origin_recorded_at TEXT;
ALTER TABLE change_event ADD COLUMN received_at TEXT;
ALTER TABLE change_event ADD COLUMN import_package_id TEXT;
ALTER TABLE change_event ADD COLUMN merge_kind TEXT;
ALTER TABLE change_event ADD COLUMN merge_group TEXT;
ALTER TABLE change_event ADD COLUMN merge_note TEXT;

CREATE INDEX IF NOT EXISTS ix_event_origin ON change_event(origin_device, origin_seq);
CREATE INDEX IF NOT EXISTS ix_event_package ON change_event(import_package_id);

-- 2) 会议人员保留“来源永久档案标识”，本机不自动回写永久专家库
ALTER TABLE participant ADD COLUMN origin_expert_id TEXT;

-- 3) 备份登记补记“旧备份识别结果”
ALTER TABLE backup_record ADD COLUMN content_kind TEXT;
ALTER TABLE backup_record ADD COLUMN completeness TEXT;
ALTER TABLE backup_record ADD COLUMN restorable INTEGER;
ALTER TABLE backup_record ADD COLUMN discovered_path TEXT;
ALTER TABLE backup_record ADD COLUMN scan_note TEXT;

-- 4) 数据交换记录（导出与导入共用一张表，direction 区分）
CREATE TABLE sync_package (
    package_id      TEXT PRIMARY KEY,
    direction       TEXT NOT NULL,              -- export / import
    package_type    TEXT NOT NULL,              -- full / meeting / incremental
    format_version  INTEGER NOT NULL DEFAULT 1,
    app_version     TEXT,
    schema_version  INTEGER,
    created_at      TEXT NOT NULL,
    source_instance TEXT,
    target_instance TEXT,
    conference_ids  TEXT,                       -- JSON 数组
    base_json       TEXT,                       -- 基础版本与同步范围
    scope_json      TEXT,                       -- 共享清单
    file_name       TEXT,
    file_size       INTEGER,
    sha256          TEXT,
    encrypted       INTEGER NOT NULL DEFAULT 1,
    status          TEXT NOT NULL DEFAULT 'exported',  -- exported / previewed / merged / failed / cancelled
    counts_json     TEXT,                       -- 新增、合并、重复、冲突、待处理、附件
    plan_id         TEXT,
    recovery_backup_id TEXT,
    error           TEXT,
    operator        TEXT,
    completed_at    TEXT,
    note            TEXT
);
CREATE INDEX IF NOT EXISTS ix_package_time ON sync_package(created_at);
CREATE INDEX IF NOT EXISTS ix_package_status ON sync_package(status);

-- 5) 导入计划（预览结果），用于“预览后本机变更必须拦截”
CREATE TABLE sync_plan (
    plan_id         TEXT PRIMARY KEY,
    package_id      TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    fingerprint     TEXT NOT NULL,              -- 预览时本机数据指纹
    summary_json    TEXT,
    plan_json       TEXT,
    status          TEXT NOT NULL DEFAULT 'preview',  -- preview / committed / stale / discarded
    committed_at    TEXT,
    note            TEXT
);

-- 6) 已见过的事件（幂等与“同一事件 ID 不同内容”检测）
CREATE TABLE sync_event_seen (
    event_id        TEXT PRIMARY KEY,
    content_sha256  TEXT NOT NULL,
    origin_instance TEXT,
    origin_seq      INTEGER,
    package_id      TEXT,
    first_seen_at   TEXT NOT NULL,
    apply_status    TEXT NOT NULL,              -- direct / merged / duplicate / conflict / rejected
    local_event_id  TEXT,
    note            TEXT
);
CREATE INDEX IF NOT EXISTS ix_seen_instance ON sync_event_seen(origin_instance, origin_seq);

-- 7) 对端实例同步进度与缺失事件
CREATE TABLE sync_peer (
    instance_id     TEXT PRIMARY KEY,
    label           TEXT,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT,
    last_package_at TEXT,
    received_events INTEGER NOT NULL DEFAULT 0,
    last_origin_seq INTEGER,
    outbound_seq    INTEGER,
    missing_json    TEXT,                       -- 缺失事件序号区间
    note            TEXT
);

-- 8) 冲突处理中心
CREATE TABLE sync_conflict (
    conflict_id     TEXT PRIMARY KEY,
    package_id      TEXT NOT NULL,
    plan_id         TEXT,
    conference_id   TEXT,
    kind            TEXT NOT NULL,              -- field / business / identity / dependency / attachment
    code            TEXT,
    obj_type        TEXT,
    obj_id          TEXT,
    field_key       TEXT,
    participant_id  TEXT,
    room_id         TEXT,
    assignment_id   TEXT,
    base_json       TEXT,
    local_json      TEXT,
    incoming_json   TEXT,
    local_event_id  TEXT,
    incoming_event_id TEXT,
    origin_instance TEXT,
    origin_operator TEXT,
    origin_reason   TEXT,
    origin_source   TEXT,
    origin_changed_at TEXT,
    attachment_ids  TEXT,
    impact_json     TEXT,
    status          TEXT NOT NULL DEFAULT 'open',   -- open / resolved / deferred
    resolution      TEXT,                       -- mine / import / manual
    resolution_note TEXT,
    resolved_by     TEXT,
    resolved_at     TEXT,
    resolution_event_id TEXT,
    created_at      TEXT NOT NULL,
    merge_group     TEXT
);
CREATE INDEX IF NOT EXISTS ix_conflict_status ON sync_conflict(status);
CREATE INDEX IF NOT EXISTS ix_conflict_package ON sync_conflict(package_id);

-- 9) 数据包内事件的原始内容登记（不参与正式状态，供审计与冲突复核）
CREATE TABLE sync_raw_event (
    package_id      TEXT NOT NULL,
    event_id        TEXT NOT NULL,
    origin_instance TEXT,
    origin_seq      INTEGER,
    event_type      TEXT,
    recorded_at     TEXT,
    payload_json    TEXT,
    content_sha256  TEXT,
    apply_status    TEXT,
    local_event_id  TEXT,
    PRIMARY KEY (package_id, event_id)
);
