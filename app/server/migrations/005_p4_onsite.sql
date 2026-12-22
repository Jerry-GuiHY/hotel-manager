-- P4 现场会务：状态字典、签到、预计到达、联系记录、实际入住、三方核查、
-- 房源释放、任务中心。版本：5
-- 说明：本迁移只新增表与状态定义，不改动 P3 房源与分房表的语义。

-- 1. 状态字典扩展：自定义状态必须绑定业务语义（semantic），
--    房源释放等动作只依据语义判断，不依据状态文字。
ALTER TABLE status_def ADD COLUMN conference_id TEXT;
ALTER TABLE status_def ADD COLUMN semantic TEXT;
ALTER TABLE status_def ADD COLUMN description TEXT;
ALTER TABLE status_def ADD COLUMN is_custom INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS uq_status_global ON status_def (dimension, code) WHERE conference_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_status_conf ON status_def (conference_id, dimension, code) WHERE conference_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_status_semantic ON status_def (dimension, semantic);

-- 全局默认状态（会议内可覆盖显示名称，不可删除语义）
INSERT OR IGNORE INTO status_def (status_id, dimension, code, label, impact, order_index, is_default, is_active, semantic, description) VALUES
 ('st_att_pending',   'attendance', 'pending',          '待确认参会', 'neutral',  10, 1, 1, 'attendance_pending',   '尚未确认是否参会'),
 ('st_att_confirmed', 'attendance', 'confirmed',        '确认参会',   'positive', 20, 1, 1, 'attendance_confirmed', '已确认到会'),
 ('st_att_declined',  'attendance', 'declined',         '确认不来',   'negative', 30, 1, 1, 'attendance_declined',  '明确表示不参会'),
 ('st_con_none',      'contact',    'not_contacted',    '未联系',     'neutral',  10, 1, 1, 'contact_none',         '尚未联系'),
 ('st_con_done',      'contact',    'contacted',        '已联系',     'positive', 20, 1, 1, 'contact_done',         '已取得联系'),
 ('st_con_noanswer',  'contact',    'no_answer',        '未接电话',   'warning',  30, 1, 1, 'contact_no_answer',    '拨打电话无人接听'),
 ('st_con_waiting',   'contact',    'waiting_feedback', '等待反馈',   'warning',  40, 1, 1, 'contact_waiting',      '已联系，等待对方答复'),
 ('st_cki_not',       'checkin',    'not_checked_in',   '未签到',     'neutral',  10, 1, 1, 'checkin_none',         '尚未完成现场签到'),
 ('st_cki_done',      'checkin',    'checked_in',       '已签到',     'positive', 20, 1, 1, 'checkin_done',         '已完成现场签到'),
 ('st_lod_pending',   'lodging',    'pending',          '待安排',     'neutral',  10, 1, 1, 'lodging_pending',      '尚未安排住宿'),
 ('st_lod_arranged',  'lodging',    'arranged',         '已安排',     'positive', 20, 1, 1, 'lodging_arranged',     '已有正式住宿安排，尚未入住'),
 ('st_lod_await',     'lodging',    'await_checkin',    '待入住',     'neutral',  30, 1, 1, 'lodging_await_checkin','已到会但尚未办理入住'),
 ('st_lod_in',        'lodging',    'checked_in',       '实际入住',   'positive', 40, 1, 1, 'lodging_checked_in',   '酒店记录已实际入住'),
 ('st_lod_self',      'lodging',    'self',             '自行住宿',   'neutral',  50, 1, 1, 'lodging_self',         '确认不由会议安排住宿'),
 ('st_lod_cancel',    'lodging',    'cancelled',        '取消住宿',   'negative', 60, 1, 1, 'lodging_cancelled',    '已确认取消会议住宿'),
 ('st_lod_out',       'lodging',    'checked_out',      '已退房',     'neutral',  70, 1, 1, 'lodging_checked_out',  '已办理退房'),
 ('st_lod_none',      'lodging',    'none',             '无需住宿',   'neutral',  80, 1, 1, 'lodging_none',         '本地人员，无需住宿'),
 ('st_room_vacant',   'room',       'vacant',           '空闲',       'neutral',  10, 1, 1, 'room_vacant',          '无计划或实际占用'),
 ('st_room_reserved', 'room',       'reserved',         '预留',       'neutral',  20, 1, 1, 'room_reserved',        '为特定用途或人员预留'),
 ('st_room_locked',   'room',       'locked',           '锁定',       'warning',  30, 1, 1, 'room_locked',          '人工锁定，禁止自动改写'),
 ('st_room_planned',  'room',       'planned_occupied', '计划占用',   'neutral',  40, 1, 1, 'room_planned',         '已有正式住宿安排'),
 ('st_room_actual',   'room',       'actual_occupied',  '实际占用',   'positive', 50, 1, 1, 'room_actual',          '酒店记录显示已实际入住'),
 ('st_room_pending',  'room',       'pending_release',  '待核实释放', 'warning',  60, 1, 1, 'room_pending_release', '符合释放条件但尚未完成核实'),
 ('st_room_unavail',  'room',       'unavailable',      '不可用',     'negative', 70, 1, 1, 'room_unavailable',     '维修、征用等原因不可用'),
 ('st_ver_pending',   'stay_verify','pending',          '待核实',     'warning',  10, 1, 1, 'verify_pending',       '酒店记录尚未核实'),
 ('st_ver_ok',        'stay_verify','verified',         '已核实',     'positive', 20, 1, 1, 'verify_confirmed',     '已与酒店或本人核实'),
 ('st_ver_reject',    'stay_verify','rejected',         '已排除',     'negative', 30, 1, 1, 'verify_rejected',      '经核实该记录无效或不属于本人');

-- 2. 签到、预计到达与联系记录
CREATE TABLE IF NOT EXISTS checkin_record (
    checkin_id      TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    participant_id  TEXT NOT NULL,
    checkin_at      TEXT NOT NULL,
    method          TEXT NOT NULL DEFAULT 'manual',
    source          TEXT,
    status          TEXT NOT NULL DEFAULT 'active',
    revoked_at      TEXT,
    revoke_reason   TEXT,
    note            TEXT,
    import_batch_id TEXT,
    operator        TEXT,
    created_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id),
    FOREIGN KEY (participant_id) REFERENCES participant (participant_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_checkin_active ON checkin_record (conference_id, participant_id)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_checkin_conf ON checkin_record (conference_id, checkin_at);

CREATE TABLE IF NOT EXISTS arrival_plan (
    participant_id  TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    expected_at     TEXT,
    delayed         INTEGER NOT NULL DEFAULT 0,
    delay_reason    TEXT,
    transport_note  TEXT,
    contact_note    TEXT,
    updated_at      TEXT NOT NULL,
    updated_by      TEXT,
    created_event_id TEXT,
    FOREIGN KEY (participant_id) REFERENCES participant (participant_id)
);

CREATE TABLE IF NOT EXISTS contact_log (
    log_id          TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    participant_id  TEXT NOT NULL,
    contacted_at    TEXT NOT NULL,
    channel         TEXT,
    result          TEXT NOT NULL,
    note            TEXT,
    operator        TEXT,
    created_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (participant_id) REFERENCES participant (participant_id)
);
CREATE INDEX IF NOT EXISTS idx_contact_person ON contact_log (participant_id, contacted_at);

-- 3. 签到/入住导入批次
CREATE TABLE IF NOT EXISTS ops_import_batch (
    batch_id        TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    kind            TEXT NOT NULL,
    filename        TEXT NOT NULL,
    rel_path        TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    sheet           TEXT,
    header_row      INTEGER NOT NULL DEFAULT 1,
    mapping_json    TEXT,
    status          TEXT NOT NULL DEFAULT 'uploaded',
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    committed_at    TEXT,
    event_id        TEXT,
    summary_json    TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id)
);
CREATE INDEX IF NOT EXISTS idx_ops_batch_conf ON ops_import_batch (conference_id, kind, created_at);

CREATE TABLE IF NOT EXISTS ops_import_row (
    row_id          TEXT PRIMARY KEY,
    batch_id        TEXT NOT NULL,
    row_no          INTEGER NOT NULL,
    raw_json        TEXT,
    action          TEXT,
    match_state     TEXT,
    participant_id  TEXT,
    stay_id         TEXT,
    message         TEXT,
    applied_event_id TEXT,
    FOREIGN KEY (batch_id) REFERENCES ops_import_batch (batch_id)
);
CREATE INDEX IF NOT EXISTS idx_ops_row_batch ON ops_import_row (batch_id, row_no);

-- 4. 酒店实际入住
CREATE TABLE IF NOT EXISTS stay_record (
    stay_id             TEXT PRIMARY KEY,
    conference_id       TEXT NOT NULL,
    participant_id      TEXT,
    guest_name_raw      TEXT NOT NULL,
    hotel               TEXT,
    building            TEXT,
    room_no             TEXT,
    physical_room_type  TEXT,
    physical_capacity   INTEGER,
    stay_start          TEXT,
    stay_end            TEXT,
    checkin_at          TEXT,
    checkout_at         TEXT,
    share_mode          TEXT NOT NULL DEFAULT 'unknown',
    roommates_text      TEXT,
    source              TEXT,
    verify_status       TEXT NOT NULL DEFAULT 'pending',
    verify_note         TEXT,
    evidence_attachment_id TEXT,
    import_batch_id     TEXT,
    raw_json            TEXT,
    status              TEXT NOT NULL DEFAULT 'active',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    created_event_id    TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stay_active ON stay_record (conference_id, participant_id, hotel, room_no, stay_start)
    WHERE status = 'active' AND participant_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_stay_room ON stay_record (conference_id, hotel, building, room_no, stay_start);

-- 5. 房源释放记录
CREATE TABLE IF NOT EXISTS release_record (
    release_id      TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    room_id         TEXT NOT NULL,
    participant_id  TEXT,
    assignment_id   TEXT,
    bed_no          INTEGER,
    scope           TEXT NOT NULL DEFAULT 'bed',
    days_json       TEXT NOT NULL,
    reason          TEXT NOT NULL,
    requested_by    TEXT,
    source_type     TEXT,
    source_ref      TEXT,
    before_json     TEXT,
    after_json      TEXT,
    status          TEXT NOT NULL DEFAULT 'confirmed',
    note            TEXT,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    confirmed_at    TEXT,
    created_event_id TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id),
    FOREIGN KEY (room_id) REFERENCES room (room_id)
);
CREATE INDEX IF NOT EXISTS idx_release_conf ON release_record (conference_id, created_at);

CREATE TABLE IF NOT EXISTS room_status (
    room_id         TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    status_code     TEXT NOT NULL,
    semantic        TEXT NOT NULL,
    source          TEXT,
    note            TEXT,
    updated_at      TEXT NOT NULL,
    updated_by      TEXT,
    created_event_id TEXT,
    FOREIGN KEY (room_id) REFERENCES room (room_id)
);

-- 6. 任务中心
CREATE TABLE IF NOT EXISTS task (
    task_id                TEXT PRIMARY KEY,
    conference_id          TEXT,
    title                  TEXT NOT NULL,
    category               TEXT NOT NULL,
    source_type            TEXT NOT NULL,
    source_ref             TEXT,
    reason                 TEXT,
    priority               TEXT NOT NULL DEFAULT 'normal',
    status                 TEXT NOT NULL DEFAULT 'pending',
    assignee               TEXT,
    due_at                 TEXT,
    related_participant_id TEXT,
    related_room_id        TEXT,
    related_org_name       TEXT,
    dedupe_key             TEXT,
    result                 TEXT,
    created_by             TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    closed_at              TEXT,
    created_event_id       TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_task_open_dedupe ON task (conference_id, dedupe_key)
    WHERE dedupe_key IS NOT NULL AND status NOT IN ('done', 'cancelled');
CREATE INDEX IF NOT EXISTS idx_task_conf ON task (conference_id, status, priority);

CREATE TABLE IF NOT EXISTS task_log (
    log_id          TEXT PRIMARY KEY,
    task_id         TEXT NOT NULL,
    at              TEXT NOT NULL,
    operator        TEXT,
    action          TEXT NOT NULL,
    note            TEXT,
    result          TEXT,
    status_after    TEXT,
    event_id        TEXT,
    FOREIGN KEY (task_id) REFERENCES task (task_id)
);
CREATE INDEX IF NOT EXISTS idx_task_log_task ON task_log (task_id, at);

CREATE TABLE IF NOT EXISTS task_event (
    task_id         TEXT NOT NULL,
    event_id        TEXT NOT NULL,
    PRIMARY KEY (task_id, event_id),
    FOREIGN KEY (task_id) REFERENCES task (task_id)
);

-- 7. 三方核查差异
CREATE TABLE IF NOT EXISTS discrepancy (
    discrepancy_id  TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    code            TEXT NOT NULL,
    severity        TEXT NOT NULL DEFAULT 'warning',
    participant_id  TEXT,
    room_id         TEXT,
    detail_json     TEXT,
    fingerprint     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open',
    task_id         TEXT,
    detected_at     TEXT NOT NULL,
    last_detected_at TEXT NOT NULL,
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    resolved_at     TEXT,
    resolved_note   TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_discrepancy_open ON discrepancy (conference_id, fingerprint)
    WHERE status = 'open';
CREATE INDEX IF NOT EXISTS idx_disc_conf ON discrepancy (conference_id, status, code);
