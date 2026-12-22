"""自定义字段：定义、选项、排序、隐藏与停用（稳定 ID，不物理删除）。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3

from ..core.events import current_state, register_applier, write_event
from ..core.ids import uuid7

DATA_TYPES = {"text", "number", "date", "select", "multiselect", "bool", "textarea", "ref_org", "ref_dept"}
SCOPES = {"expert", "participant", "org"}
KEY_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{1,40}$")


def _option_id(field_id: str, code: str) -> str:
    return "opt_" + hashlib.sha1(f"{field_id}|{code}".encode()).hexdigest()[:16]


def _apply(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    if is_delete or state is None:
        conn.execute("DELETE FROM field_option WHERE field_id = ?", (obj_id,))
        conn.execute("DELETE FROM field_def WHERE field_id = ?", (obj_id,))
        return
    conn.execute(
        """INSERT INTO field_def
           (field_id, scope, conference_id, key, label, data_type, required, default_value, options_json,
            order_index, is_active, internal_semantic, storage, is_locked, visible)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(field_id) DO UPDATE SET
             scope=excluded.scope, conference_id=excluded.conference_id, key=excluded.key,
             label=excluded.label, data_type=excluded.data_type, required=excluded.required,
             default_value=excluded.default_value, options_json=excluded.options_json,
             order_index=excluded.order_index, is_active=excluded.is_active,
             internal_semantic=excluded.internal_semantic, storage=excluded.storage,
             is_locked=excluded.is_locked, visible=excluded.visible""",
        (
            obj_id, state.get("scope"), state.get("conference_id"), state.get("key"), state.get("label"),
            state.get("data_type"), int(bool(state.get("required"))),
            json.dumps(state.get("default_value"), ensure_ascii=False) if state.get("default_value") is not None else None,
            json.dumps(state.get("options") or [], ensure_ascii=False),
            int(state.get("order_index") or 0), int(bool(state.get("is_active", True))),
            state.get("internal_semantic"), state.get("storage") or "custom",
            int(bool(state.get("is_locked"))), int(bool(state.get("visible", True))),
        ),
    )
    conn.execute("DELETE FROM field_option WHERE field_id = ?", (obj_id,))
    for index, option in enumerate(state.get("options") or []):
        conn.execute(
            "INSERT OR REPLACE INTO field_option (option_id, field_id, code, label, order_index, is_active) VALUES (?,?,?,?,?,1)",
            (_option_id(obj_id, str(option.get("code"))), obj_id, str(option.get("code")), str(option.get("label")), index),
        )


register_applier("field_def", _apply)


def _state_from_row(row) -> dict:
    return {
        "scope": row["scope"], "conference_id": row["conference_id"], "key": row["key"], "label": row["label"],
        "data_type": row["data_type"], "required": bool(row["required"]),
        "default_value": json.loads(row["default_value"]) if row["default_value"] else None,
        "options": json.loads(row["options_json"]) if row["options_json"] else [],
        "order_index": row["order_index"], "is_active": bool(row["is_active"]),
        "internal_semantic": row["internal_semantic"], "storage": row["storage"],
        "is_locked": bool(row["is_locked"]), "visible": bool(row["visible"]),
    }


def list_fields(conn, scope: str, conference_id: str | None = None, include_inactive: bool = False,
                conference_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM field_def WHERE scope = ?"
    params: list = [scope]
    if conference_id:
        if conference_only:
            sql += " AND conference_id = ?"
        else:
            sql += " AND (conference_id IS NULL OR conference_id = ?)"
        params.append(conference_id)
    if not include_inactive:
        sql += " AND is_active = 1"
    sql += " ORDER BY order_index, key"
    rows = conn.execute(sql, params).fetchall()
    return [{"field_id": row["field_id"], **_state_from_row(row)} for row in rows]


def _validate(state: dict, *, creating: bool, conn) -> None:
    if state["scope"] not in SCOPES:
        raise ValueError("作用域只能是 expert / participant / org")
    if not KEY_RE.match(state["key"] or ""):
        raise ValueError("字段标识必须为字母开头的字母/数字/下划线组合（2–41 位）")
    if state["data_type"] not in DATA_TYPES:
        raise ValueError("不支持的字段类型")
    if not str(state.get("label") or "").strip():
        raise ValueError("字段名称不能为空")
    if state["data_type"] in ("select", "multiselect"):
        options = state.get("options") or []
        if not options:
            raise ValueError("单选/多选字段至少需要一个选项")
        codes = [str(o.get("code")) for o in options]
        if any(not c for c in codes) or len(set(codes)) != len(codes):
            raise ValueError("选项编码不能为空且不能重复")
        if any(not str(o.get("label") or "").strip() for o in options):
            raise ValueError("选项名称不能为空")
    if creating:
        row = conn.execute(
            "SELECT 1 FROM field_def WHERE scope = ? AND COALESCE(conference_id,'') = COALESCE(?,'') AND key = ?",
            (state["scope"], state["conference_id"], state["key"]),
        ).fetchone()
        if row:
            raise ValueError("同一作用域内字段标识已存在")


def create(conn, payload: dict, *, device_id: str, operator: str | None, audit: dict) -> dict:
    state = {
        "scope": payload.get("scope"), "conference_id": payload.get("conference_id") or None,
        "key": (payload.get("key") or "").strip(), "label": (payload.get("label") or "").strip(),
        "data_type": payload.get("data_type") or "text", "required": bool(payload.get("required")),
        "default_value": payload.get("default_value"),
        "options": [{"code": str(o.get("code")), "label": str(o.get("label"))} for o in (payload.get("options") or [])],
        "order_index": int(payload.get("order_index") or 999), "is_active": True, "is_locked": False,
        "visible": bool(payload.get("visible", True)), "internal_semantic": None, "storage": "custom",
    }
    _validate(state, creating=True, conn=conn)
    fid = uuid7()
    event = write_event(
        conn, event_type="field_create", category="field",
        conference_id=state["conference_id"],
        mutations=[{"obj_type": "field_def", "obj_id": fid, "state": state}],
        device_id=device_id, operator=operator, source_type="界面配置",
        description=f"新增字段：{state['label']}（{state['key']}）",
    )
    return {"field_id": fid, "event": event, "field": {**state, "field_id": fid}}


def update(conn, field_id: str, payload: dict, *, device_id: str, operator: str | None, audit: dict) -> dict:
    before = _state_from_row(conn.execute("SELECT * FROM field_def WHERE field_id = ?", (field_id,)).fetchone()) if conn.execute(
        "SELECT 1 FROM field_def WHERE field_id = ?", (field_id,)
    ).fetchone() else None
    if not before:
        raise LookupError("字段不存在")
    after = dict(before)
    for key in ("label", "required", "default_value", "order_index", "visible", "is_active"):
        if key in payload:
            after[key] = payload[key]
    if "options" in payload:
        after["options"] = [{"code": str(o.get("code")), "label": str(o.get("label"))} for o in (payload.get("options") or [])]
    if before["is_locked"]:
        if "is_active" in payload and not payload["is_active"]:
            raise ValueError("系统必需字段不能停用（可隐藏，但不影响内部语义）")
        for protected in ("data_type", "key", "storage", "scope", "conference_id"):
            if protected in payload and payload[protected] != before[protected]:
                raise ValueError("系统必需字段不能修改类型、标识与作用域")
    _validate(after, creating=False, conn=conn)
    event = write_event(
        conn, event_type="field_update", category="field",
        conference_id=after.get("conference_id"),
        mutations=[{"obj_type": "field_def", "obj_id": field_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event, "field": {**after, "field_id": field_id}}


def deactivate(conn, field_id: str, *, device_id: str, operator: str | None, audit: dict) -> dict:
    return update(conn, field_id, {"is_active": False}, device_id=device_id, operator=operator, audit=audit)
