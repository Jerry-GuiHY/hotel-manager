-- 008 RC2 界面简化：人员备注落库
-- 版本：8
-- 说明：备注是会议人员的内置字段（仅属于本次会议，不自动同步永久专家库）。
--       历史库升级时仅新增列，不改动已有数据；旧备份与旧数据包仍可读取。

ALTER TABLE participant ADD COLUMN note TEXT;

CREATE INDEX IF NOT EXISTS idx_part_note ON participant (conference_id, note);
