"""冲突处理中心：列表、展示口径与四种处理动作（保留本机/采用导入/手动调整/暂不处理）。

- 解决冲突必须填写原因，走统一审计（写入新事件，不删除双方原始事件）；
- 业务冲突不能直接“采用导入”，只能保留本机、手动重新调整或暂缓；
- 暂缓的冲突进入待核实区域，并作为后续合并/分房写入的限制条件。
"""

from __future__ import annotations

import json
import sqlite3

from ..core.events import current_state, write_event
from ..core.ids import uuid7
from ..core.labels import code_label, field_label, object_label, status_label, value_label
from ..db import now_iso, transaction
from . import sync_rules


def _loads(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return raw


def _participant_name(conn, pid):
    if not pid:
        return ""
    row = conn.execute("SELECT name, conference_id FROM participant WHERE participant_id=?", (pid,)).fetchone()
    return row["name"] if row else ""


def _room_name(conn, rid):
    if not rid:
        return ""
    row = conn.execute("SELECT hotel, building, room_no, internal_code FROM room WHERE room_id=?", (rid,)).fetchone()
    if not row:
        return ""
    return f"{row['hotel'] or ''}{row['building'] or ''}{row['room_no'] or row['internal_code'] or ''}".strip()


def _value_text(key, value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "是" if value else "否"
    if value is None:
        return "（空）"
    return str(value_label(key, value)) if isinstance(value, (str, int, float)) else json.dumps(value, ensure_ascii=False)


def list_conflicts(conn, *, conference_id: str | None = None, status: str | None = None,
                   package_id: str | None = None, limit: int = 200) -> dict:
    sql = "SELECT * FROM sync_conflict WHERE 1=1"
    params: list = []
    if conference_id:
        sql += " AND conference_id=?"
        params.append(conference_id)
    if status == "open":
        sql += " AND status IN ('open','deferred')"
    elif status:
        sql += " AND status=?"
        params.append(status)
    if package_id:
        sql += " AND package_id=?"
        params.append(package_id)
    sql += " ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'deferred' THEN 1 ELSE 2 END, created_at DESC LIMIT ?"
    params.append(max(1, min(500, limit)))
    rows = conn.execute(sql, params).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        obj_type = item.get("obj_type")
        item["obj_label"] = object_label(obj_type)
        item["field_label"] = field_label(item.get("field_key"))
        item["kind_label"] = status_label(item.get("kind"))
        item["status_label"] = status_label(item.get("status"))
        item["resolution_label"] = status_label(item.get("resolution")) if item.get("resolution") else ""
        item["code_label"] = code_label(item.get("code"))
        pid = item.get("participant_id")
        rid = item.get("room_id")
        item["participant_name"] = _participant_name(conn, pid)
        item["room_name"] = _room_name(conn, rid)
        item["object_name"] = item["participant_name"] or item["room_name"] or ""
        item["base_value"] = _value_text(item.get("field_key"), _loads(item.get("base_json")))
        item["local_value"] = _value_text(item.get("field_key"), _loads(item.get("local_json")))
        item["incoming_value"] = _value_text(item.get("field_key"), _loads(item.get("incoming_json")))
        impact = _loads(item.get("impact_json")) or {}
        item["impact"] = impact
        item["message"] = impact.get("message") or item["code_label"]
        item["attachment_names"] = _attachment_names(conn, item.get("incoming_event_id"))
        _fill_local_side(conn, item)
        item["origin_evidence"] = item["attachment_names"]
        items.append(item)
    summary = {
        "total": len(items),
        "open": sum(1 for i in items if i["status"] == "open"),
        "deferred": sum(1 for i in items if i["status"] == "deferred"),
        "resolved": sum(1 for i in items if i["status"] == "resolved"),
        "field": sum(1 for i in items if i["kind"] == "field"),
        "business": sum(1 for i in items if i["kind"] == "business"),
    }
    return {"items": items, "summary": summary,
            "definitions": "同一冲突只登记一次；业务冲突按完整业务变更组挂起，不做部分字段合并。"}


def _attachment_names(conn, event_id) -> list[str]:
    if not event_id:
        return []
    return [r["original_name"] for r in conn.execute(
        """SELECT a.original_name FROM event_attachment ea JOIN attachment a ON a.attachment_id=ea.attachment_id
           WHERE ea.event_id=?""", (event_id,)).fetchall()]


def _fill_local_side(conn, item: dict) -> None:
    """补齐冲突的本机一侧：操作人、原因、来源、时间、证据附件。"""
    event_id = item.get("local_event_id")
    if not event_id and item.get("obj_type") and item.get("obj_id"):
        row = conn.execute(
            """SELECT origin_event_id FROM obj_version
               WHERE obj_type=? AND obj_id=? ORDER BY valid_from_seq DESC LIMIT 1""",
            (item["obj_type"], item["obj_id"])).fetchone()
        event_id = row["origin_event_id"] if row else None
    if not event_id:
        item["local_event_id"] = None
        item["local_operator"] = ""
        item["local_reason"] = ""
        item["local_source"] = ""
        item["local_changed_at"] = ""
        item["local_evidence"] = []
        return
    row = conn.execute(
        """SELECT event_id, operator, reason_text, description, source_type, occurred_at, recorded_at
           FROM change_event WHERE event_id=?""", (event_id,)).fetchone()
    item["local_event_id"] = event_id
    if row:
        item["local_operator"] = row["operator"] or ""
        item["local_reason"] = row["reason_text"] or row["description"] or ""
        item["local_source"] = row["source_type"] or ""
        item["local_changed_at"] = row["occurred_at"] or row["recorded_at"] or ""
    else:
        item["local_operator"] = item["local_reason"] = item["local_source"] = item["local_changed_at"] = ""
    item["local_evidence"] = _attachment_names(conn, event_id)


def open_count(conn, conference_id: str | None = None) -> dict:
    sql = "SELECT status, COUNT(*) c FROM sync_conflict"
    params: list = []
    if conference_id:
        sql += " WHERE conference_id=?"
        params.append(conference_id)
    rows = conn.execute(sql + " GROUP BY status", params).fetchall()
    return {"open": sum(r["c"] for r in rows if r["status"] == "open"),
            "deferred": sum(r["c"] for r in rows if r["status"] == "deferred"),
            "total_unresolved": sum(r["c"] for r in rows if r["status"] in ("open", "deferred"))}


def _note_event(conn, *, conference_id, operator, device_id, description, event_type="sync_conflict_resolve",
                conflict_id=None) -> str:
    seq = int(conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM change_event").fetchone()["s"])
    event_id = uuid7()
    conn.execute(
        """INSERT INTO change_event (event_id, seq, conference_id, event_type, category, occurred_at, recorded_at,
           device_id, operator, source_type, description, origin_device, origin_event_id, origin_seq,
           received_at, merge_kind, merge_note)
           VALUES (?,?,?,?, 'sync', ?,?,?,?, '冲突处理中心', ?,?,?,NULL,?,?,?)""",
        (event_id, seq, conference_id, event_type, now_iso(), now_iso(), device_id or "", operator,
         description, device_id or "", conflict_id, now_iso(), "conflict_resolve",
         f"冲突编号 {conflict_id}"))
    return event_id


def resolve(conn, conflict_id: str, action: str, *, note: str, operator: str, device_id: str,
            new_value=None) -> dict:
    row = conn.execute("SELECT * FROM sync_conflict WHERE conflict_id=?", (conflict_id,)).fetchone()
    if not row:
        raise LookupError("冲突记录不存在")
    if row["status"] == "resolved":
        raise ValueError("该冲突已解决，不能重复处理")
    row = dict(row)
    if action not in ("mine", "import", "manual", "defer"):
        raise ValueError("处理动作不合法")
    if not str(note or "").strip():
        raise ValueError("解决冲突必须填写原因")
    if row["kind"] == "business" and action == "import":
        raise ValueError("业务冲突不能直接采用导入包的处理方式，请保留本机、手动调整或暂不处理")
    conference_id = row.get("conference_id")
    if not conference_id and row.get("obj_type") == "participant":
        p = conn.execute("SELECT conference_id FROM participant WHERE participant_id=?", (row["obj_id"],)).fetchone()
        conference_id = p["conference_id"] if p else None

    if action == "defer":
        with transaction(conn):
            conn.execute(
                "UPDATE sync_conflict SET status='deferred', resolution='defer', resolution_note=?, resolved_by=? WHERE conflict_id=?",
                (note, operator, conflict_id))
            event_id = _note_event(conn, conference_id=conference_id, operator=operator, device_id=device_id,
                                   description=f"冲突暂缓处理：{row['code']}。原因：{note}", conflict_id=conflict_id)
        return {"conflict_id": conflict_id, "status": "deferred", "event_id": event_id}

    event_id = None
    if action == "mine":
        with transaction(conn):
            event_id = _note_event(conn, conference_id=conference_id, operator=operator, device_id=device_id,
                                   description=f"冲突处理：保留本机修改（{row['code']}）。原因：{note}",
                                   conflict_id=conflict_id)
    elif row["kind"] == "business":
        if conference_id:
            issues = sync_rules.business_issues(conn, [conference_id])
            still = [i for i in issues if i["code"] == row["code"]]
            if still:
                raise ValueError("该业务冲突仍然存在，请先调整相关安排再标记解决：" + still[0]["message"])
        with transaction(conn):
            event_id = _note_event(conn, conference_id=conference_id, operator=operator, device_id=device_id,
                                   description=f"冲突处理：人工重新调整后复核通过（{row['code']}）。原因：{note}",
                                   conflict_id=conflict_id)
    else:
        obj_type, obj_id = row.get("obj_type"), row.get("obj_id")
        state = current_state(conn, obj_type, obj_id)
        if not state:
            raise ValueError("冲突对象已不存在，无法应用修改，请改为保留本机或暂不处理")
        field_key = row.get("field_key")
        if not field_key:
            raise ValueError("该冲突没有具体字段，无法应用字段修改")
        if action == "import":
            incoming = _loads(row.get("incoming_json"))
        else:
            if new_value is None:
                raise ValueError("手动调整必须填写新的值")
            incoming = new_value
        new_state = json.loads(json.dumps(state, ensure_ascii=False))
        if field_key.startswith("custom.") and obj_type == "participant":
            fid = field_key.split(".", 1)[1]
            new_state.setdefault("custom", {})[fid] = incoming
        else:
            new_state[field_key] = incoming
        with transaction(conn):
            result = write_event(
                conn, event_type="sync_conflict_resolve", category="sync", conference_id=conference_id,
                mutations=[{"obj_type": obj_type, "obj_id": obj_id, "state": new_state}],
                device_id=device_id, operator=operator, require_reason=True,
                reason_type="冲突处理", reason_text=note, requested_by=operator,
                source_type="冲突处理中心",
                description=f"冲突处理：{'采用导入包修改' if action == 'import' else '手动调整'}"
                            f"字段「{field_label(field_key)}」。原因：{note}")
            event_id = result.get("event_id")
            if not event_id:
                event_id = _note_event(conn, conference_id=conference_id, operator=operator, device_id=device_id,
                                       description=f"冲突处理：确认沿用本机值（{field_key}）。原因：{note}",
                                       conflict_id=conflict_id)

    with transaction(conn):
        conn.execute(
            """UPDATE sync_conflict SET status='resolved', resolution=?, resolution_note=?, resolved_by=?,
               resolved_at=?, resolution_event_id=? WHERE conflict_id=?""",
            (action, note, operator, now_iso(), event_id, conflict_id))
    return {"conflict_id": conflict_id, "status": "resolved", "action": action, "event_id": event_id}


class ConflictBlocked(ValueError):
    """未解决冲突涉及当前操作对象时，阻止会扩大冲突的写入。"""


def unresolved_for(conn, *, participant_ids=(), room_ids=(), assignment_ids=()) -> list[dict]:
    rows = conn.execute("SELECT * FROM sync_conflict WHERE status IN ('open','deferred')").fetchall()
    found = []
    pids = {x for x in participant_ids if x}
    rids = {x for x in room_ids if x}
    aids = {x for x in assignment_ids if x}
    for row in rows:
        row = dict(row)
        impact = _loads(row.get("impact_json")) or {}
        row_pids = {row.get("participant_id"), *(impact.get("participant_ids") or [])}
        row_rids = {row.get("room_id"), *(impact.get("room_ids") or [])}
        row_aids = {row.get("assignment_id"),
                    row.get("obj_id") if row.get("obj_type") == "lodging_assignment" else None}
        if (pids & row_pids) or (rids & row_rids) or (aids & row_aids):
            found.append(row)
    return found


def _conflict_brief(conn, row: dict) -> str:
    impact = _loads(row.get("impact_json")) or {}
    parts = [code_label(row.get("code") or "field_conflict")]
    pids = [x for x in {row.get("participant_id"), *(impact.get("participant_ids") or [])} if x]
    if pids:
        name = conn.execute("SELECT name FROM participant WHERE participant_id=?", (pids[0],)).fetchone()
        if name:
            parts.append(name["name"])
    rids = [x for x in {row.get("room_id"), *(impact.get("room_ids") or [])} if x]
    if rids:
        room = conn.execute("SELECT hotel, building, room_no FROM room WHERE room_id=?", (rids[0],)).fetchone()
        if room:
            parts.append(f"{room['hotel'] or ''}{room['building'] or ''}{room['room_no'] or ''}".strip())
    return "：".join([parts[0], "，".join(parts[1:])]) if len(parts) > 1 else parts[0]


def assert_no_conflict(conn, *, participant_ids=(), room_ids=(), assignment_ids=(), action="该操作") -> None:
    found = unresolved_for(conn, participant_ids=participant_ids, room_ids=room_ids,
                           assignment_ids=assignment_ids)
    if found:
        briefs = "；".join(_conflict_brief(conn, row) for row in found[:3])
        more = f"；另有 {len(found) - 3} 项" if len(found) > 3 else ""
        raise ConflictBlocked(
            f"存在与该人员/房间相关的未解决冲突（{len(found)} 项）：{briefs}{more}。"
            f"为防止扩大冲突，暂不能执行{action}。请点击右上角“前往冲突处理”或进入【数据包与冲突】处理，"
            "也可仅操作无关联的人员与房间。")


def ensure_no_open(conn, conference_id: str | None, what: str) -> None:
    """未解决冲突存在时限制可能扩大冲突的操作（合并与分房写入）。"""
    counts = open_count(conn, conference_id)
    if counts["total_unresolved"]:
        raise ValueError(
            f"存在 {counts['total_unresolved']} 项尚未解决的冲突，暂不能执行{what}。"
            "请先在【数据包与冲突】中处理或标记，避免进一步扩大不一致")


def list_exchanges(conn, *, limit: int = 100) -> dict:
    rows = conn.execute("SELECT * FROM sync_package ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["type_label"] = {"full": "完整备份包", "meeting": "单次会议包",
                              "incremental": "增量变更包"}.get(item["package_type"], item["package_type"])
        item["direction_label"] = "导出" if item["direction"] == "export" else "导入"
        item["status_label"] = status_label(item.get("status"))
        item["conference_names"] = _conference_names(conn, _loads(item.get("conference_ids")) or [])
        item["counts"] = _loads(item.get("counts_json")) or {}
        item["scope"] = _loads(item.get("scope_json")) or {}
        items.append(item)
    return {"items": items}


def _conference_names(conn, ids: list[str]) -> list[str]:
    names = []
    for cid in ids:
        row = conn.execute("SELECT name FROM conference WHERE conference_id=?", (cid,)).fetchone()
        names.append(row["name"] if row else "来源实例的会议（本机尚未建立）")
    return names or ["—"]
