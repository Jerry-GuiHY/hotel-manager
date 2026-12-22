"""会议项目管理：新建、编辑、归档、配置复制。"""

from __future__ import annotations

import json
import sqlite3

from ..db import now_iso
from ..core.events import current_state, register_applier, write_event
from ..core.ids import uuid7


def _origin_event(conn: sqlite3.Connection, obj_id: str) -> str | None:
    row = conn.execute(
        "SELECT origin_event_id FROM obj_version WHERE obj_type = 'conference' AND obj_id = ? "
        "ORDER BY valid_from_seq ASC LIMIT 1",
        (obj_id,),
    ).fetchone()
    return row["origin_event_id"] if row else None


def _apply(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    if is_delete or state is None:
        conn.execute("DELETE FROM conference WHERE conference_id = ?", (obj_id,))
        return
    conn.execute(
        """INSERT INTO conference
           (conference_id, name, start_date, end_date, stay_start, stay_end, status, config_json, note, created_at, updated_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(conference_id) DO UPDATE SET
             name=excluded.name, start_date=excluded.start_date, end_date=excluded.end_date,
             stay_start=excluded.stay_start, stay_end=excluded.stay_end, status=excluded.status,
             config_json=excluded.config_json, note=excluded.note, updated_at=excluded.updated_at""",
        (
            obj_id, state.get("name"), state.get("start_date"), state.get("end_date"),
            state.get("stay_start"), state.get("stay_end"), state.get("status") or "active",
            json.dumps(state.get("config") or {}, ensure_ascii=False), state.get("note"),
            now_iso(), now_iso(), _origin_event(conn, obj_id),
        ),
    )


register_applier("conference", _apply)


def create(conn, payload: dict, *, device_id: str, operator: str | None) -> dict:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("会议名称不能为空")
    cid = uuid7()
    state = {
        "name": name,
        "start_date": payload.get("start_date") or None,
        "end_date": payload.get("end_date") or None,
        "stay_start": payload.get("stay_start") or None,
        "stay_end": payload.get("stay_end") or None,
        "status": "active",
        "config": payload.get("config") or {},
        "note": (payload.get("note") or "").strip() or None,
    }
    event = write_event(
        conn, event_type="conference_create", category="conference",
        conference_id=cid,
        mutations=[{"obj_type": "conference", "obj_id": cid, "state": state}],
        device_id=device_id, operator=operator, source_type="界面新建",
        description=f"新建会议：{name}",
    )
    return {"conference_id": cid, "event": event}


def update(conn, conference_id: str, payload: dict, *, device_id: str, operator: str | None, audit: dict) -> dict:
    before = current_state(conn, "conference", conference_id)
    if not before:
        raise LookupError("会议不存在")
    after = dict(before)
    for key in ("name", "start_date", "end_date", "stay_start", "stay_end", "note"):
        if key in payload:
            after[key] = (payload.get(key) or "").strip() or None if isinstance(payload.get(key), str) else payload.get(key)
    if "config" in payload:
        after["config"] = payload["config"] or {}
    if not str(after.get("name") or "").strip():
        raise ValueError("会议名称不能为空")
    event = write_event(
        conn, event_type="conference_update", category="conference",
        conference_id=conference_id,
        mutations=[{"obj_type": "conference", "obj_id": conference_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event, "conference": after}


def archive(conn, conference_id: str, *, device_id: str, operator: str | None, audit: dict) -> dict:
    before = current_state(conn, "conference", conference_id)
    if not before:
        raise LookupError("会议不存在")
    after = dict(before, status="archived")
    event = write_event(
        conn, event_type="conference_archive", category="conference",
        conference_id=conference_id,
        mutations=[{"obj_type": "conference", "obj_id": conference_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event}


def copy_fields(conn, target_id: str, source_id: str, *, device_id: str, operator: str | None, audit: dict) -> dict:
    target = current_state(conn, "conference", target_id)
    source = current_state(conn, "conference", source_id)
    if not target or not source:
        raise LookupError("会议不存在")
    rows = conn.execute(
        "SELECT * FROM field_def WHERE conference_id = ? AND is_active = 1 ORDER BY order_index, key",
        (source_id,),
    ).fetchall()
    existing = {
        row["key"] for row in conn.execute(
            "SELECT key FROM field_def WHERE conference_id = ?", (target_id,)
        ).fetchall()
    }
    mutations = []
    copied = 0
    for row in rows:
        if row["key"] in existing:
            continue
        new_id = uuid7()
        state = {
            "scope": row["scope"], "conference_id": target_id, "key": row["key"], "label": row["label"],
            "data_type": row["data_type"], "required": bool(row["required"]),
            "default_value": json.loads(row["default_value"]) if row["default_value"] else None,
            "options": json.loads(row["options_json"]) if row["options_json"] else [],
            "order_index": row["order_index"], "is_active": True, "is_locked": False,
            "visible": bool(row["visible"]), "internal_semantic": row["internal_semantic"], "storage": "custom",
        }
        mutations.append({"obj_type": "field_def", "obj_id": new_id, "state": state})
        copied += 1
    if not mutations:
        return {"copied": 0, "event": None}
    event = write_event(
        conn, event_type="conference_copy_fields", category="conference",
        conference_id=target_id, mutations=mutations,
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"copied": copied, "event": event}


def list_all(conn) -> list[dict]:
    rows = conn.execute(
        """SELECT c.*,
                  (SELECT COUNT(*) FROM participant p WHERE p.conference_id = c.conference_id AND p.is_void = 0) AS participant_count,
                  (SELECT COUNT(*) FROM field_def f WHERE f.conference_id = c.conference_id) AS field_count
           FROM conference c ORDER BY c.status, c.start_date DESC, c.created_at DESC"""
    ).fetchall()
    return [dict(row) for row in rows]


def detail(conn, conference_id: str) -> dict:
    state = current_state(conn, "conference", conference_id)
    if not state:
        raise LookupError("会议不存在")
    row = conn.execute(
        """SELECT (SELECT COUNT(*) FROM participant p WHERE p.conference_id = ? AND p.is_void = 0) AS participant_count,
                  (SELECT COUNT(*) FROM field_def f WHERE f.conference_id = ?) AS field_count""",
        (conference_id, conference_id),
    ).fetchone()
    return {"conference_id": conference_id, **state, "participant_count": row["participant_count"], "field_count": row["field_count"]}
