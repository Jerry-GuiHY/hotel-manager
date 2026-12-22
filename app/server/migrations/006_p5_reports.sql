-- P5 报表中心、历史时点、备份管理。版本：6
-- 说明：本迁移只新增表与预设模板，不改动 P0—P4 业务表语义。

-- 1. 报表模板（预设与自定义共用一张表；自定义模板保存字段、顺序、分类与配色）
CREATE TABLE IF NOT EXISTS report_template (
    template_id     TEXT PRIMARY KEY,
    code            TEXT NOT NULL,
    name            TEXT NOT NULL,
    category        TEXT NOT NULL DEFAULT 'custom',
    base_code       TEXT,
    is_preset       INTEGER NOT NULL DEFAULT 0,
    is_active       INTEGER NOT NULL DEFAULT 1,
    config_json     TEXT,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    created_event_id TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_report_template_code ON report_template (code);
CREATE INDEX IF NOT EXISTS idx_report_template_category ON report_template (category, is_active);

-- 2. 导出记录（预览与下载均登记；导出不得修改正式业务数据）
CREATE TABLE IF NOT EXISTS report_export (
    export_id       TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    template_id     TEXT,
    template_code   TEXT NOT NULL,
    name            TEXT NOT NULL,
    format          TEXT NOT NULL,
    scope_kind      TEXT NOT NULL DEFAULT 'current',
    as_of           TEXT,
    seq             INTEGER,
    params_json     TEXT,
    row_count       INTEGER NOT NULL DEFAULT 0,
    file_rel        TEXT,
    file_size       INTEGER,
    sha256          TEXT,
    status          TEXT NOT NULL DEFAULT 'preview',
    warnings_json   TEXT,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (conference_id) REFERENCES conference (conference_id)
);
CREATE INDEX IF NOT EXISTS idx_report_export_conf ON report_export (conference_id, created_at);

-- 3. 历史状态恢复记录：恢复只新增变更事件，不删除旧历史
CREATE TABLE IF NOT EXISTS history_restore (
    restore_id      TEXT PRIMARY KEY,
    conference_id   TEXT NOT NULL,
    source_at       TEXT NOT NULL,
    source_seq      INTEGER NOT NULL,
    diff_json       TEXT,
    conflict_json   TEXT,
    reason          TEXT NOT NULL,
    source_type     TEXT,
    source_ref      TEXT,
    restore_point   TEXT,
    event_id        TEXT,
    status          TEXT NOT NULL DEFAULT 'preview',
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    applied_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_history_restore_conf ON history_restore (conference_id, created_at);

-- 4. 备份记录：自动、手动、重要操作前恢复点
CREATE TABLE IF NOT EXISTS backup_record (
    backup_id       TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    reason          TEXT,
    path_rel        TEXT NOT NULL,
    size            INTEGER NOT NULL DEFAULT 0,
    sha256          TEXT,
    app_version     TEXT,
    schema_version  INTEGER,
    manifest_json   TEXT,
    status          TEXT NOT NULL DEFAULT 'ok',
    verified_at     TEXT,
    verified_note   TEXT,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    note            TEXT
);
CREATE INDEX IF NOT EXISTS idx_backup_kind ON backup_record (kind, created_at);

-- 5. 预设报表模板（管理员可复制、编辑、另存；预设本身不允许删除）
INSERT OR IGNORE INTO report_template
 (template_id, code, name, category, base_code, is_preset, is_active, config_json, created_at, updated_at) VALUES
 ('rt_preset_participant_all','participant_all','参会人员总表','preset','participant_all',1,1,'{"classification":"mutually_exclusive","description":"会议全部有效参会人员"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_participant_province','participant_province','按省份分类人员表','preset','participant_province',1,1,'{"classification":"mutually_exclusive","group_by":"province"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_key_reception','key_reception','嘉宾及重点接待人员表','preset','key_reception',1,1,'{"classification":"mutually_exclusive","keywords":["嘉宾","重要","特邀","VIP","校长","书记","院长","主任","部长","司长","理事长","会长","秘书长","教授","研究员"]}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_lodging_master','lodging_master','住宿安排总表','preset','lodging_master',1,1,'{"classification":"mutually_exclusive","description":"全部需要会议住宿的人员及正式安排"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_lodging_satisfied','lodging_satisfied','满足原意愿人员表','preset','lodging_satisfied',1,1,'{"classification":"mutually_exclusive","subset_of":"lodging_master"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_lodging_coordinate','lodging_coordinate','需要协调人员表','preset','lodging_coordinate',1,1,'{"classification":"mutually_exclusive","subset_of":"lodging_master"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_lodging_self','lodging_self','自行住宿人员表','preset','lodging_self',1,1,'{"classification":"mutually_exclusive","subset_of":"lodging_master"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_lodging_shared','lodging_shared','合住人员表','preset','lodging_shared',1,1,'{"classification":"dimension_overlap","description":"合住关系维度，允许与住宿安排总表重叠，不参与互斥分类计算"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_checkin_list','checkin_list','签到人员表','preset','checkin_list',1,1,'{"classification":"dimension_overlap"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_stay_list','stay_list','实际入住人员表','preset','stay_list',1,1,'{"classification":"dimension_overlap"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_room_inventory','room_inventory','房源库存及释放统计表','preset','room_inventory',1,1,'{"classification":"room_dimension","description":"按房型与酒店统计，整间房分类互斥"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_discrepancy_list','discrepancy_list','待核实差异表','preset','discrepancy_list',1,1,'{"classification":"dimension_overlap"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_task_list','task_list','工作任务表','preset','task_list',1,1,'{"classification":"dimension_overlap"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_change_log','change_log','动态变更记录表','preset','change_log',1,1,'{"classification":"dimension_overlap"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_expert_db','expert_db','永久专家数据库','preset','expert_db',1,1,'{"classification":"reference","description":"跨会议永久档案，不受会议范围限制"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z'),
 ('rt_preset_org_db','org_db','永久单位数据库','preset','org_db',1,1,'{"classification":"reference","description":"跨会议永久档案，不受会议范围限制"}','2026-12-03T00:00:00Z','2026-12-03T00:00:00Z');
