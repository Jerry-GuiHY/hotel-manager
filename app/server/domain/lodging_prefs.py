"""P3 住宿意愿与指定合住。原始意愿与当前意愿分开保存。"""

from __future__ import annotations

import json
import sqlite3

from ..core.events import current_state, register_applier, write_event
from ..core.ids import uuid7
from ..db import now_iso

SINGLE_MODES = ("must_single", "prefer_single", "no_preference")
ROOMMATE_STATUS = ("confirmed", "pending", "unregistered", "declined", "cancelled")


def _apply_pref(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("DELETE FROM lodging_pref WHERE pref_id=?", (obj_id,))
        return
    conn.execute(
        """INSERT INTO lodging_pref
           (pref_id, participant_id, conference_id, needs_lodging, single_preference, accept_share,
            priorities_json, rejects_json, preferred_roommates_json, allow_roommate_change, allow_auto_match,
            special_needs, stay_start, stay_end, original_json, current_json, status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(pref_id) DO UPDATE SET
             needs_lodging=excluded.needs_lodging, single_preference=excluded.single_preference,
             accept_share=excluded.accept_share, priorities_json=excluded.priorities_json,
             rejects_json=excluded.rejects_json, preferred_roommates_json=excluded.preferred_roommates_json,
             allow_roommate_change=excluded.allow_roommate_change, allow_auto_match=excluded.allow_auto_match,
             special_needs=excluded.special_needs, stay_start=excluded.stay_start, stay_end=excluded.stay_end,
             original_json=excluded.original_json, current_json=excluded.current_json, status=excluded.status, updated_at=excluded.updated_at""",
        (obj_id, state.get("participant_id"), state.get("conference_id"), int(bool(state.get("needs_lodging", 1))),
         state.get("single_preference") or "no_preference", int(bool(state.get("accept_share", 1))),
         json.dumps(state.get("priorities") or [], ensure_ascii=False),
         json.dumps(state.get("rejects") or [], ensure_ascii=False),
         json.dumps(state.get("preferred_roommates") or [], ensure_ascii=False),
         int(bool(state.get("allow_roommate_change", 1))), int(bool(state.get("allow_auto_match", 1))),
         state.get("special_needs"), state.get("stay_start"), state.get("stay_end"),
         json.dumps(state.get("original") or {}, ensure_ascii=False),
         json.dumps(state.get("current") or {}, ensure_ascii=False), state.get("status") or "active", now_iso(), now_iso()),
    )


register_applier("lodging_pref", _apply_pref)


def _apply_roommate(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        conn.execute("DELETE FROM roommate_request WHERE request_id=?", (obj_id,))
        return
    conn.execute(
        """INSERT INTO roommate_request
           (request_id, conference_id, requester_id, target_id, target_name, status, allow_change, note, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(request_id) DO UPDATE SET target_id=excluded.target_id, target_name=excluded.target_name,
             status=excluded.status, allow_change=excluded.allow_change, note=excluded.note, updated_at=excluded.updated_at""",
        (obj_id, state.get("conference_id"), state.get("requester_id"), state.get("target_id"),
         state.get("target_name"), state.get("status") or "pending", int(bool(state.get("allow_change", 1))),
         state.get("note"), now_iso(), now_iso()),
    )


register_applier("roommate_request", _apply_roommate)


def _participant(conn, participant_id):
    p = current_state(conn, "participant", participant_id)
    if not p or p.get("is_void"):
        raise LookupError("人员不存在或已移出会议")
    return p


def _validate_choices(conn, conference_id, items, label):
    if not isinstance(items, list):
        raise ValueError(f"{label}必须是有序数组")
    result = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"{label}第 {idx + 1} 项格式错误")
        room_type_id = item.get("room_type_id")
        occupancy = item.get("occupancy") or "single"
        if occupancy not in ("single", "shared"):
            raise ValueError(f"{label}第 {idx + 1} 项入住方式必须为 single 或 shared")
        if not conn.execute("SELECT 1 FROM room_type WHERE room_type_id=? AND conference_id=? AND is_active=1",
                            (room_type_id, conference_id)).fetchone():
            raise ValueError(f"{label}第 {idx + 1} 项房型不存在")
        result.append({"room_type_id": room_type_id, "occupancy": occupancy})
    return result


def get_pref(conn, participant_id):
    row = conn.execute("SELECT * FROM lodging_pref WHERE participant_id=?", (participant_id,)).fetchone()
    if not row:
        return None
    p = _participant(conn, participant_id)
    prefs = {k: json.loads(row[k]) if k.endswith("_json") and row[k] else ([] if k != "original_json" and k != "current_json" else {})
             for k in ("priorities_json", "rejects_json", "preferred_roommates_json", "original_json", "current_json")}
    return {
        "pref_id": row["pref_id"], "participant_id": participant_id, "conference_id": row["conference_id"],
        "name": p["name"], "needs_lodging": bool(row["needs_lodging"]),
        "single_preference": row["single_preference"], "accept_share": bool(row["accept_share"]),
        "priorities": prefs["priorities_json"], "rejects": prefs["rejects_json"],
        "preferred_roommates": prefs["preferred_roommates_json"],
        "allow_roommate_change": bool(row["allow_roommate_change"]), "allow_auto_match": bool(row["allow_auto_match"]),
        "special_needs": row["special_needs"], "stay_start": row["stay_start"], "stay_end": row["stay_end"],
        "original": prefs["original_json"], "current": prefs["current_json"], "status": row["status"],
        "updated_at": row["updated_at"],
    }


def list_prefs(conn, conference_id):
    rows = conn.execute(
        """SELECT lp.*, p.name, p.gender, p.org_name_snapshot, p.province, p.attendance_status
           FROM lodging_pref lp JOIN participant p ON p.participant_id=lp.participant_id
           WHERE lp.conference_id=? ORDER BY p.name""", (conference_id,)
    ).fetchall()
    items = []
    for row in rows:
        item = get_pref(conn, row["participant_id"])
        item.update({"gender": row["gender"], "org_name": row["org_name_snapshot"], "province": row["province"],
                     "attendance_status": row["attendance_status"]})
        items.append(item)
    return items


def set_pref(conn, participant_id, payload, *, device_id, operator, audit=None) -> dict:
    p = _participant(conn, participant_id)
    conference_id = p["conference_id"]
    existing = conn.execute("SELECT * FROM lodging_pref WHERE participant_id=?", (participant_id,)).fetchone()
    needs = bool(payload.get("needs_lodging", 1))
    single = payload.get("single_preference") or ("must_single" if not payload.get("accept_share", True) else "no_preference")
    if single not in SINGLE_MODES:
        raise ValueError("单住意愿取值不合法")
    priorities = _validate_choices(conn, conference_id, payload.get("priorities") or [], "房型优先顺序")
    rejects = _validate_choices(conn, conference_id, payload.get("rejects") or [], "拒绝房型")
    roommates = payload.get("preferred_roommates") or []
    if not isinstance(roommates, list):
        raise ValueError("指定合住人员必须是数组")
    current = {
        "needs_lodging": needs, "single_preference": single,
        "accept_share": bool(payload.get("accept_share", True)),
        "priorities": priorities, "rejects": rejects, "preferred_roommates": roommates,
        "allow_roommate_change": bool(payload.get("allow_roommate_change", True)),
        "allow_auto_match": bool(payload.get("allow_auto_match", True)),
        "special_needs": payload.get("special_needs") or None,
        "stay_start": payload.get("stay_start") or p.get("stay_start") or None,
        "stay_end": payload.get("stay_end") or p.get("stay_end") or None,
    }
    original = json.loads(existing["original_json"]) if existing and existing["original_json"] else current
    pref_id = existing["pref_id"] if existing else uuid7()
    state = {"participant_id": participant_id, "conference_id": conference_id, "status": "active",
             "original": original, "current": current, **current}
    if existing and payload.get("reset_original"):
        state["original"] = current
    event = write_event(conn, event_type="lodging_pref_update" if existing else "lodging_pref_create",
                        category="lodging", conference_id=conference_id,
                        mutations=[{"obj_type": "lodging_pref", "obj_id": pref_id, "state": state}],
                        device_id=device_id, operator=operator, require_reason=bool(existing),
                        **(audit or {}))
    return {"pref_id": pref_id, "event": event, "preference": get_pref(conn, participant_id)}


def batch_set(conn, ids, payload, *, device_id, operator, audit) -> dict:
    from ..db import transaction
    if not ids:
        raise ValueError("未选择人员")
    applied = []
    with transaction(conn):
        for idx, pid in enumerate(ids, start=1):
            item_audit = dict(audit or {})
            item_audit["description"] = f"{item_audit.get('description') or '批量设置住宿意愿'}（第 {idx} 人）"
            existing = get_pref(conn, pid)
            merged = {**(existing.get("current") if existing else {}), **payload}
            try:
                applied.append({"participant_id": pid, **set_pref(conn, pid, merged, device_id=device_id,
                                                                  operator=operator, audit=item_audit)})
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"批量设置第 {idx} 人失败，已全部回滚：{exc}") from exc
    return {"updated": len(applied), "items": applied}


def roommates(conn, conference_id, include_inactive=False):
    rows = conn.execute(
        """SELECT r.*, p1.name AS requester_name, p2.name AS target_participant_name,
                  p2.is_void AS target_void, p2.attendance_status AS target_attendance
           FROM roommate_request r JOIN participant p1 ON p1.participant_id=r.requester_id
           LEFT JOIN participant p2 ON p2.participant_id=r.target_id
           WHERE r.conference_id=? ORDER BY r.created_at DESC""", (conference_id,)
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        if row["status"] == "pending" and (row["target_void"] or row["target_attendance"] == "declined"):
            item["status"] = "cancelled"
        items.append(item)
    return items


def create_roommate(conn, conference_id, requester_id, target_id=None, target_name=None, note=None,
                    *, device_id, operator):
    _participant(conn, requester_id)
    if target_id:
        target = current_state(conn, "participant", target_id)
        status = "pending" if target and not target.get("is_void") and target.get("attendance_status") != "declined" else "cancelled"
    else:
        status = "unregistered"
    rid = uuid7()
    state = {"conference_id": conference_id, "requester_id": requester_id, "target_id": target_id,
             "target_name": target_name, "status": status, "allow_change": True, "note": note,
             "updated_at": now_iso()}
    event = write_event(conn, event_type="roommate_request_create", category="lodging", conference_id=conference_id,
                        mutations=[{"obj_type": "roommate_request", "obj_id": rid, "state": state}],
                        device_id=device_id, operator=operator, source_type="住宿意愿",
                        description=f"提出指定合住：{target_name or target_id}")
    return {"request_id": rid, "status": status, "event": event}


def update_roommate(conn, request_id, status, *, device_id, operator, audit, allow_change=None):
    if status not in ROOMMATE_STATUS:
        raise ValueError("合住请求状态不合法")
    row = conn.execute("SELECT * FROM roommate_request WHERE request_id=?", (request_id,)).fetchone()
    if not row:
        raise LookupError("合住请求不存在")
    if status == "confirmed" and row["status"] != "pending":
        raise ValueError("只有待确认的单方请求可以确认")
    state = {**{k: row[k] for k in row.keys()}, "status": status, "updated_at": now_iso()}
    if allow_change is not None:
        state["allow_change"] = bool(allow_change)
    event = write_event(conn, event_type="roommate_request_update", category="lodging", conference_id=row["conference_id"],
                        mutations=[{"obj_type": "roommate_request", "obj_id": request_id, "state": state}],
                        device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"event": event, "status": status}
