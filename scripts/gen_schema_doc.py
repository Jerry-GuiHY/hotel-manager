"""生成数据库结构文档（基于全新数据库实际 schema）。"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

from app.server.config import APP_VERSION, TARGET_SCHEMA_VERSION, load_paths
from app.server.db import init_and_migrate

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        paths = load_paths(root=ROOT, data_dir=str(Path(tmp) / "data"))
        init_and_migrate(paths.db, paths.migrations, paths.backups)
        conn = sqlite3.connect(paths.db)
        rows = conn.execute("""SELECT type, name, sql FROM sqlite_master
                               WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'
                               ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 ELSE 2 END, name""").fetchall()
        lines = [f"-- 会议嘉宾与住宿管理系统 数据库结构（schema {TARGET_SCHEMA_VERSION} / 应用版本 {APP_VERSION}）",
                 "-- 由 scripts/gen_schema_doc.py 从实际迁移后的数据库导出",
                 f"-- 表数量：{sum(1 for r in rows if r[0] == 'table')}；索引/触发器：{sum(1 for r in rows if r[0] != 'table')}", ""]
        for typ, name, sql in rows:
            lines.append(f"-- {typ}: {name}")
            lines.append(sql + ";")
            lines.append("")
        (ROOT / "docs" / "06_数据库结构.sql").write_text("\n".join(lines), encoding="utf-8")
        conn.close()
        print(f"written {len(rows)} objects")


if __name__ == "__main__":
    main()
