-- 002 会议、字段、专家、单位、会议人员快照、设备身份
-- 版本：2
-- 说明：P1 业务表；历史表（change_event/change_item/obj_version）加不可修改触发器。

CREATE TABLE IF NOT EXISTS conference (
    conference_id   TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    start_date      TEXT,
    end_date        TEXT,
    stay_start      TEXT,
    stay_end        TEXT,
    status          TEXT NOT NULL DEFAULT 'active',
    config_json     TEXT,
    note            TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_conference_status ON conference (status, start_date);

-- 字段定义补充：存储方式、是否锁定、是否可见
ALTER TABLE field_def ADD COLUMN storage TEXT NOT NULL DEFAULT 'custom';
ALTER TABLE field_def ADD COLUMN is_locked INTEGER NOT NULL DEFAULT 0;
ALTER TABLE field_def ADD COLUMN visible INTEGER NOT NULL DEFAULT 1;
CREATE UNIQUE INDEX IF NOT EXISTS uq_field_scope_key ON field_def (scope, COALESCE(conference_id, ''), key);

CREATE TABLE IF NOT EXISTS org (
    org_id          TEXT PRIMARY KEY,
    standard_name   TEXT NOT NULL,
    province        TEXT,
    city            TEXT,
    org_type        TEXT,
    parent_id       TEXT,
    contact         TEXT,
    phone           TEXT,
    note            TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_org_province ON org (province, standard_name);
CREATE INDEX IF NOT EXISTS idx_org_name ON org (standard_name);

CREATE TABLE IF NOT EXISTS org_alias (
    alias_id        TEXT PRIMARY KEY,
    org_id          TEXT NOT NULL,
    alias           TEXT NOT NULL,
    norm            TEXT NOT NULL,
    source          TEXT,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES org (org_id)
);
CREATE INDEX IF NOT EXISTS idx_alias_norm ON org_alias (norm);
CREATE INDEX IF NOT EXISTS idx_alias_org ON org_alias (org_id);

CREATE TABLE IF NOT EXISTS dept (
    dept_id         TEXT PRIMARY KEY,
    org_id          TEXT NOT NULL,
    name            TEXT NOT NULL,
    alias_json      TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (org_id) REFERENCES org (org_id)
);
CREATE INDEX IF NOT EXISTS idx_dept_org ON dept (org_id);

CREATE TABLE IF NOT EXISTS expert (
    expert_id       TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    gender          TEXT,
    phone           TEXT,
    phone_alt       TEXT,
    org_id          TEXT,
    dept_id         TEXT,
    province        TEXT,
    position        TEXT,
    title           TEXT,
    level           TEXT,
    age             INTEGER,
    age_as_of       TEXT,
    note            TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    merged_into     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_expert_name ON expert (name);
CREATE INDEX IF NOT EXISTS idx_expert_phone ON expert (phone);
CREATE INDEX IF NOT EXISTS idx_expert_org ON expert (org_id);

CREATE TABLE IF NOT EXISTS participant (
    participant_id  TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    expert_id       TEXT,
    name            TEXT NOT NULL,
    gender          TEXT,
    phone           TEXT,
    org_id          TEXT,
    org_name_snapshot TEXT,
    dept_id         TEXT,
    dept_name_snapshot TEXT,
    province        TEXT,
    position        TEXT,
    title           TEXT,
    level           TEXT,
    age             INTEGER,
    age_as_of       TEXT,
    attendance_status TEXT NOT NULL DEFAULT 'pending',
    contact_status  TEXT NOT NULL DEFAULT 'not_contacted',
    checkin_status  TEXT NOT NULL DEFAULT 'not_checked_in',
    arrival_status  TEXT,
    expected_arrival_date TEXT,
    lodging_status  TEXT NOT NULL DEFAULT 'pending',
    needs_verification INTEGER NOT NULL DEFAULT 0,
    dedupe_state    TEXT,
    is_void         INTEGER NOT NULL DEFAULT 0,
    source_batch_id TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id),
    FOREIGN KEY (expert_id) REFERENCES expert (expert_id)
);
CREATE INDEX IF NOT EXISTS idx_part_conf ON participant (conference_id, is_void);
CREATE INDEX IF NOT EXISTS idx_part_expert ON participant (expert_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_part_expert ON participant (conference_id, expert_id)
    WHERE expert_id IS NOT NULL AND is_void = 0;

CREATE TABLE IF NOT EXISTS device_identity (
    device_id       TEXT PRIMARY KEY,
    label           TEXT,
    machine_key     TEXT,
    program_root    TEXT,
    origin_device_id TEXT,
    pending_change  INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS identity_pair (
    pair_id         TEXT PRIMARY KEY,
    a_expert_id     TEXT NOT NULL,
    b_expert_id     TEXT NOT NULL,
    decision        TEXT NOT NULL,
    note            TEXT,
    decided_by      TEXT,
    decided_at      TEXT NOT NULL,
    event_id        TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_identity_pair ON identity_pair (a_expert_id, b_expert_id);

CREATE TABLE IF NOT EXISTS expert_merge_log (
    merge_id        TEXT PRIMARY KEY,
    master_id       TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',
    event_id        TEXT,
    created_at      TEXT NOT NULL,
    undone_event_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_merge_master ON expert_merge_log (master_id);

CREATE TABLE IF NOT EXISTS expert_merge_move (
    merge_id        TEXT PRIMARY KEY,
    participant_id  TEXT NOT NULL,
    from_expert_id  TEXT NOT NULL,
    to_expert_id    TEXT NOT NULL
);

-- 历史表不可被普通业务操作修改或删除（应用层约束之外的数据库层保障）
CREATE TRIGGER IF NOT EXISTS trg_event_no_update BEFORE UPDATE ON change_event
BEGIN SELECT RAISE(ABORT, '历史事件不可修改'); END;
CREATE TRIGGER IF NOT EXISTS trg_event_no_delete BEFORE DELETE ON change_event
BEGIN SELECT RAISE(ABORT, '历史事件不可删除'); END;
CREATE TRIGGER IF NOT EXISTS trg_item_no_update BEFORE UPDATE ON change_item
BEGIN SELECT RAISE(ABORT, '字段变更记录不可修改'); END;
CREATE TRIGGER IF NOT EXISTS trg_item_no_delete BEFORE DELETE ON change_item
BEGIN SELECT RAISE(ABORT, '字段变更记录不可删除'); END;
CREATE TRIGGER IF NOT EXISTS trg_version_no_update BEFORE UPDATE ON obj_version
BEGIN SELECT RAISE(ABORT, '对象版本快照不可修改'); END;
CREATE TRIGGER IF NOT EXISTS trg_version_no_delete BEFORE DELETE ON obj_version
BEGIN SELECT RAISE(ABORT, '对象版本快照不可删除'); END;

-- 内置字段（永久专家档案）
INSERT OR IGNORE INTO field_def (field_id, scope, conference_id, key, label, data_type, required, default_value, options_json, order_index, is_active, internal_semantic, storage, is_locked, visible) VALUES
 ('fld_expert_name',      'expert', NULL, 'name',      '姓名',       'text',       1, NULL, NULL, 10, 1, 'identity', 'column', 1, 1),
 ('fld_expert_gender',    'expert', NULL, 'gender',    '性别',       'select',     0, NULL, '[{"code":"male","label":"男"},{"code":"female","label":"女"},{"code":"unknown","label":"未知"}]', 20, 1, 'gender', 'column', 1, 1),
 ('fld_expert_phone',     'expert', NULL, 'phone',     '手机号',     'text',       0, NULL, NULL, 30, 1, NULL, 'column', 1, 1),
 ('fld_expert_phone_alt', 'expert', NULL, 'phone_alt', '备用电话',   'text',       0, NULL, NULL, 40, 1, NULL, 'column', 0, 1),
 ('fld_expert_org',       'expert', NULL, 'org_id',    '单位',       'ref_org',    0, NULL, NULL, 50, 1, NULL, 'column', 1, 1),
 ('fld_expert_dept',      'expert', NULL, 'dept_id',   '学院/部门',   'ref_dept',   0, NULL, NULL, 60, 1, NULL, 'column', 0, 1),
 ('fld_expert_province',  'expert', NULL, 'province',  '省份',       'text',       0, NULL, NULL, 70, 1, NULL, 'column', 0, 1),
 ('fld_expert_position',  'expert', NULL, 'position',  '职务',       'text',       0, NULL, NULL, 80, 1, NULL, 'column', 0, 1),
 ('fld_expert_title',     'expert', NULL, 'title',     '职称',       'text',       0, NULL, NULL, 90, 1, NULL, 'column', 0, 1),
 ('fld_expert_level',     'expert', NULL, 'level',     '职级',       'text',       0, NULL, NULL, 100, 1, NULL, 'column', 0, 1),
 ('fld_expert_age',       'expert', NULL, 'age',       '年龄',       'number',     0, NULL, NULL, 110, 1, 'age', 'column', 0, 1),
 ('fld_expert_age_asof',  'expert', NULL, 'age_as_of',  '年龄截止日期', 'date',     0, NULL, NULL, 115, 1, 'age', 'column', 0, 1),
 ('fld_expert_note',      'expert', NULL, 'note',      '备注',       'textarea',   0, NULL, NULL, 120, 1, NULL, 'column', 0, 1);

-- 内置字段（会议人员快照）
INSERT OR IGNORE INTO field_def (field_id, scope, conference_id, key, label, data_type, required, default_value, options_json, order_index, is_active, internal_semantic, storage, is_locked, visible) VALUES
 ('fld_part_name',      'participant', NULL, 'name',      '姓名',     'text',   1, NULL, NULL, 10, 1, 'identity', 'column', 1, 1),
 ('fld_part_gender',    'participant', NULL, 'gender',    '性别',     'select', 0, NULL, '[{"code":"male","label":"男"},{"code":"female","label":"女"},{"code":"unknown","label":"未知"}]', 20, 1, 'gender', 'column', 1, 1),
 ('fld_part_phone',     'participant', NULL, 'phone',     '手机号',   'text',   0, NULL, NULL, 30, 1, NULL, 'column', 1, 1),
 ('fld_part_org',       'participant', NULL, 'org_id',    '单位',     'ref_org', 0, NULL, NULL, 40, 1, NULL, 'column', 0, 1),
 ('fld_part_dept',      'participant', NULL, 'dept_id',   '学院/部门', 'ref_dept', 0, NULL, NULL, 50, 1, NULL, 'column', 0, 1),
 ('fld_part_province',  'participant', NULL, 'province',  '省份',     'text',   0, NULL, NULL, 60, 1, NULL, 'column', 0, 1),
 ('fld_part_position',  'participant', NULL, 'position',  '职务',     'text',   0, NULL, NULL, 70, 1, NULL, 'column', 0, 1),
 ('fld_part_title',     'participant', NULL, 'title',     '职称',     'text',   0, NULL, NULL, 80, 1, NULL, 'column', 0, 1),
 ('fld_part_level',     'participant', NULL, 'level',     '职级',     'text',   0, NULL, NULL, 90, 1, NULL, 'column', 0, 1),
 ('fld_part_age',       'participant', NULL, 'age',       '年龄',     'number', 0, NULL, NULL, 100, 1, 'age', 'column', 0, 1),
 ('fld_part_age_asof',  'participant', NULL, 'age_as_of', '年龄截止日期', 'date', 0, NULL, NULL, 105, 1, 'age', 'column', 0, 1),
 ('fld_part_note',      'participant', NULL, 'note',      '备注',     'textarea', 0, NULL, NULL, 110, 1, NULL, 'column', 0, 1);
