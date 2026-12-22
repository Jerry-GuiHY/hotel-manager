"""导出 P5 预设报表模板清单。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
conn = sqlite3.connect(ROOT / "data" / "app.db")
conn.row_factory = sqlite3.Row
rows = conn.execute("SELECT * FROM report_template WHERE is_preset=1 ORDER BY template_id").fetchall()
items = []
for r in rows:
    cfg = json.loads(r["config_json"] or "{}")
    items.append({
        "template_id": r["template_id"], "code": r["code"], "name": r["name"],
        "category": r["category"], "fields": cfg.get("fields"),
        "filters": cfg.get("filters"), "group_by": cfg.get("group_by"),
        "sort": cfg.get("sort"),
    })
out = {"count": len(items), "items": items}
(ROOT / "docs" / "P5_报表模板清单.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))
conn.close()