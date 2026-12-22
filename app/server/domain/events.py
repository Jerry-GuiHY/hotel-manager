"""全局动态事件中心：筛选、详情、对象时间轴。"""

from __future__ import annotations

import json
import sqlite3


def _build(filters: dict) -> tuple[str, list]:
    sql = "SELECT e.* FROM change_event e WHERE 1=1"
    where: list[str] = []
    params: list = []
    if filters.get("conference_id"):
        where.append("e.conference_id = ?")
        params.append(filters["conference_id"])
    if filters.get("event_type"):
        where.append("e.event_type = ?")
        params.append(filters["event_type"])
    if filters.get("category"):
        where.append("e.category = ?")
        params.append(filters["category"])
    if filters.get("reason_type"):
        where.append("e.reason_type = ?")
        params.append(filters["reason_type"])
    if filters.get("source_type"):
        where.append("e.source_type = ?")
        params.append(filters["source_type"])
    if filters.get("operator"):
        where.append("e.operator LIKE ?")
        params.append(f"%{filters['operator']}%")
    if filters.get("from"):
        where.append("e.recorded_at >= ?")
        params.append(filters["from"])
    if filters.get("to"):
        where.append("e.recorded_at <= ?")
        params.append(filters["to"] + "T23:59:59Z")
    if filters.get("q"):
        where.append("(e.description LIKE ? OR e.reason_text LIKE ? OR e.requested_by LIKE ?)")
        params += [f"%{filters['q']}%"] * 3
    if filters.get("object_type") or filters.get("object_id") or filters.get("field_key"):
        sub = "SELECT 1 FROM change_item i WHERE i.event_id = e.event_id"
        sub_params: list = []
        if filters.get("object_type"):
            sub += " AND i.object_type = ?"
            sub_params.append(filters["object_type"])
        if filters.get("object_id"):
            sub += " AND i.object_id = ?"
            sub_params.append(filters["object_id"])
        if filters.get("field_key"):
            sub += " AND i.field_key = ?"
            sub_params.append(filters["field_key"])
        where.append("EXISTS (" + sub + ")")
        params += sub_params
    if where:
        sql += " AND " + " AND ".join(where)
    return sql, params


def list_events(conn: sqlite3.Connection, filters: dict, page: int = 1, page_size: int = 30) -> dict:
    base_sql, params = _build(filters)
    total = conn.execute(
        base_sql.replace("SELECT e.*", "SELECT COUNT(*) AS c", 1), params
    ).fetchone()["c"]
    page = max(1, page)
    page_size = max(1, min(200, page_size))
    rows = conn.execute(
        base_sql + " ORDER BY e.seq DESC LIMIT ? OFFSET ?", params + [page_size, (page - 1) * page_size]
    ).fetchall()
    items = []
    for row in rows:
        item_count = conn.execute("SELECT COUNT(*) c FROM change_item WHERE event_id=?", (row["event_id"],)).fetchone()["c"]
        objects = [
            dict(item) for item in conn.execute(
                "SELECT DISTINCT object_type, object_id FROM change_item WHERE event_id=?", (row["event_id"],)
            ).fetchall()
        ]
        items.append({**dict(row), "item_count": item_count, "objects": objects})
    return {"total": total, "page": page, "page_size": page_size, "items": items}


def event_detail(conn: sqlite3.Connection, event_id: str) -> dict:
    row = conn.execute("SELECT * FROM change_event WHERE event_id=?", (event_id,)).fetchone()
    if not row:
        raise LookupError("事件不存在")
    items = []
    for item in conn.execute(
        "SELECT * FROM change_item WHERE event_id=? ORDER BY seq, field_key", (event_id,)
    ).fetchall():
        items.append({
            **dict(item),
            "before": json.loads(item["before_json"]) if item["before_json"] else None,
            "after": json.loads(item["after_json"]) if item["after_json"] else None,
        })
    attachments = [
        dict(a) for a in conn.execute(
            """SELECT a.* FROM event_attachment ea JOIN attachment a ON a.attachment_id=ea.attachment_id
               WHERE ea.event_id=?""", (event_id,)
        ).fetchall()
    ]
    try:
        declared = json.loads(row["attachment_ids"] or "[]")
    except Exception:  # noqa: BLE001
        declared = []
    present = {a["attachment_id"] for a in attachments}
    omitted = [aid for aid in declared if aid not in present]
    return {**dict(row), "items": items, "attachments": attachments,
            "attachments_omitted_count": len(omitted)}


def event_types(conn: sqlite3.Connection) -> list[str]:
    return [row["event_type"] for row in conn.execute(
        "SELECT DISTINCT event_type FROM change_event ORDER BY event_type"
    ).fetchall()]
