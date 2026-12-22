-- P3 房源、房型、住宿意愿、指定合住与分房结果
-- 版本：4

CREATE TABLE IF NOT EXISTS room_type (
    room_type_id    TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    code            TEXT NOT NULL,
    name            TEXT NOT NULL,
    max_occupancy   INTEGER NOT NULL DEFAULT 1,
    price_single    TEXT,
    price_shared    TEXT,
    sort_order      INTEGER NOT NULL DEFAULT 100,
    reserved_beds   INTEGER NOT NULL DEFAULT 0,
    note            TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_room_type_code ON room_type (conference_id, code);
CREATE INDEX IF NOT EXISTS idx_room_type_sort ON room_type (conference_id, sort_order);

CREATE TABLE IF NOT EXISTS room (
    room_id         TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    room_type_id    TEXT NOT NULL,
    hotel           TEXT,
    building        TEXT,
    floor           TEXT,
    room_no         TEXT,
    internal_code   TEXT NOT NULL,
    max_occupancy   INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'available',
    reserved_beds   INTEGER NOT NULL DEFAULT 0,
    stay_start      TEXT,
    stay_end        TEXT,
    note            TEXT,
    sort_order      INTEGER NOT NULL DEFAULT 100,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id),
    FOREIGN KEY (room_type_id) REFERENCES room_type (room_type_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_room_internal ON room (conference_id, internal_code);
CREATE INDEX IF NOT EXISTS idx_room_type ON room (room_type_id, sort_order);

CREATE TABLE IF NOT EXISTS lodging_pref (
    pref_id         TEXT PRIMARY KEY,
    participant_id  TEXT NOT NULL,
    conference_id   TEXT NOT NULL,
    needs_lodging   INTEGER NOT NULL DEFAULT 1,
    single_preference TEXT NOT NULL DEFAULT 'no_preference',
    accept_share    INTEGER NOT NULL DEFAULT 1,
    priorities_json TEXT,
    rejects_json    TEXT,
    preferred_roommates_json TEXT,
    allow_roommate_change INTEGER NOT NULL DEFAULT 1,
    allow_auto_match INTEGER NOT NULL DEFAULT 1,
    special_needs   TEXT,
    stay_start      TEXT,
    stay_end        TEXT,
    original_json   TEXT,
    current_json    TEXT,
    status          TEXT NOT NULL DEFAULT 'active',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (participant_id) REFERENCES participant (participant_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_lodging_pref_participant ON lodging_pref (participant_id);
CREATE INDEX IF NOT EXISTS idx_lodging_pref_conf ON lodging_pref (conference_id, status);

CREATE TABLE IF NOT EXISTS roommate_request (
    request_id      TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    requester_id    TEXT NOT NULL,
    target_id       TEXT,
    target_name     TEXT,
    status          TEXT NOT NULL DEFAULT 'pending',
    allow_change    INTEGER NOT NULL DEFAULT 1,
    note            TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id),
    FOREIGN KEY (requester_id) REFERENCES participant (participant_id)
);
CREATE INDEX IF NOT EXISTS idx_roommate_conf ON roommate_request (conference_id, status);
CREATE INDEX IF NOT EXISTS idx_roommate_requester ON roommate_request (requester_id);

CREATE TABLE IF NOT EXISTS lodging_assignment (
    assignment_id   TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    participant_id  TEXT NOT NULL,
    room_id         TEXT NOT NULL,
    bed_no          INTEGER,
    occupancy_mode  TEXT NOT NULL DEFAULT 'single',
    status          TEXT NOT NULL DEFAULT 'planned',
    locked          INTEGER NOT NULL DEFAULT 0,
    run_id          TEXT,
    stay_start      TEXT,
    stay_end        TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id),
    FOREIGN KEY (participant_id) REFERENCES participant (participant_id),
    FOREIGN KEY (room_id) REFERENCES room (room_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_assignment ON lodging_assignment (conference_id, participant_id)
    WHERE status <> 'cancelled';
CREATE INDEX IF NOT EXISTS idx_assignment_room ON lodging_assignment (room_id, status);

CREATE TABLE IF NOT EXISTS allocation_run (
    run_id          TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    status          TEXT NOT NULL,
    objective_json  TEXT,
    params_json     TEXT,
    result_json     TEXT,
    data_version    TEXT,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    applied_at      TEXT,
    applied_event_id TEXT,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id)
);
CREATE INDEX IF NOT EXISTS idx_alloc_run_conf ON allocation_run (conference_id, created_at);

CREATE TABLE IF NOT EXISTS allocation_issue (
    issue_id        TEXT PRIMARY KEY,
    run_id          TEXT NOT NULL,
    participant_id  TEXT,
    room_id         TEXT,
    code            TEXT NOT NULL,
    message         TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES allocation_run (run_id)
);
CREATE INDEX IF NOT EXISTS idx_alloc_issue_run ON allocation_issue (run_id);

-- 人员优先级默认规则（管理员可在界面完整替换/排序，不写死在程序）
INSERT OR IGNORE INTO app_settings (key, value, updated_at) VALUES (
  'lodging_priority',
  '[{"field":"position","label":"职务","order":[]},{"field":"title","label":"职称","order":[]},{"field":"level","label":"职级","order":[]},{"field":"age","label":"年龄","order":[]}]',
  '2026-12-02T00:00:00Z'
);
